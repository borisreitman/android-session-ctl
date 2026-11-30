"""Everything done to a connected device. The CLI and the plugin API both go through here.

Durations are in seconds, except where a name ends in `ms`.
"""

import json
import math
import os
import re
import shutil
import struct
import tempfile
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path, PurePosixPath

from .adb import CtlError, quote, write_private
from .fragments import dump_failure, parse_activities, summarize
from .ui import Snapshot, describe_element, is_element, parse_target, ref_of, show_target, signature

_PACKAGE_RE = re.compile(r"[A-Za-z]\w*(\.[A-Za-z]\w*)+", re.A)
_NAME_RE = re.compile(r"[\w.-]+", re.A)
# Every picture and file this tool adds goes under one of these folders of the main user's storage. They are temporary:
# the resident helper removes the folders when it starts and when it exits (PICTURES and FILES in helper/Helper.java).
_STORAGE = "/storage/emulated/0/"
_PICTURES = "Pictures/android-session-ctl"
_FILES = "Documents/android-session-ctl"


class Locked(CtlError):
    """The phone is locked, or its screen is off: waiting would not help."""


def check_package(package):
    if not package or not _PACKAGE_RE.fullmatch(package):
        raise CtlError(f"Not a package name: {package or '(none)'}")
    return package


def cache_directory(env=None):
    env = os.environ if env is None else env
    return Path(env.get("ANDROID_SESSION_CTL_CACHE_DIR") or Path.home() / ".cache" / "android-session-ctl")


KEYS = {
    "back": "BACK", "home": "HOME", "enter": "ENTER", "tab": "TAB", "delete": "DEL", "escape": "ESCAPE", "search": "SEARCH",
    "menu": "MENU", "recents": "APP_SWITCH", "wake": "WAKEUP", "sleep": "SLEEP", "up": "DPAD_UP", "down": "DPAD_DOWN",
    "left": "DPAD_LEFT", "right": "DPAD_RIGHT", "volume-up": "VOLUME_UP", "volume-down": "VOLUME_DOWN",
}  # fmt: skip


def key_code(key):
    k = str(key)
    if re.fullmatch(r"[0-9]+|KEYCODE_[A-Z0-9_]+", k):
        return k
    name = KEYS.get(k.lower())
    if not name:
        raise CtlError(f"Unknown key '{k}'. Use {', '.join(KEYS)}, a KEYCODE_ name or a number.")
    return f"KEYCODE_{name}"


def input_text_chunks(text):
    """The `input text` argument(s) that type a string exactly."""
    if re.search(r"[^\x20-\x7e]", text):
        raise CtlError("`input text` can only type printable ASCII (no newlines or accented characters).")
    if not text:
        return []
    # `input text` turns "%s" into a space, so a literal "%s" is sent in two pieces.
    return [chunk.replace(" ", "%s") for chunk in re.split(r"(?<=%)(?=s)", text)]


# The system photo picker, under the names it has had.
PHOTO_PICKERS = (
    "com.google.android.photopicker",
    "com.android.photopicker",
    "com.google.android.providers.media.module",
    "com.android.providers.media.module",
)


# The system file picker.
FILE_PICKERS = ("com.google.android.documentsui", "com.android.documentsui")


def picker_label(date):
    """What the photo picker calls a picture of this date, on a phone set to English and a 12-hour clock."""
    return f"Photo taken on {date:%b} {date.day}, {date.year} {date.hour % 12 or 12}:{date:%M %p}"


def picture_path(subpath):
    """Where a picture, or a folder of them, is on the phone, given its path inside the pictures folder."""
    return _temporary_path(_PICTURES, "picture", subpath)


def file_path(subpath):
    """Where a file, or a folder of them, is on the phone, given its path inside the files folder."""
    return _temporary_path(_FILES, "file", subpath)


def _temporary_path(folder, kind, subpath):
    names = str(subpath).split("/")
    # No name starts with a dot, so none is "..": the path stays inside the folder.
    if not all(_NAME_RE.fullmatch(name) and not name.startswith(".") for name in names):
        raise CtlError(
            f"Bad {kind} path: {subpath or '(none)'} (names of letters, digits, '.', '_' and '-', separated by '/', "
            "none starting with '.')"
        )
    return f"{_STORAGE}{folder}/{'/'.join(names)}"


def parse_prefs(output):
    """Values from the lines of a shared preferences file, one element to a line."""
    out = {}
    # Lines picked out of a file are not a document, so each is parsed by itself.
    for line in output.split("\n"):
        try:
            nodes = ET.fromstring(f"<line>{line}</line>")
        except ET.ParseError:
            continue  # part of a longer value
        for node in nodes:
            name, value = node.get("name"), node.get("value")
            if name is None:
                continue
            if node.tag == "string":
                out[name] = node.text or ""
            elif node.tag == "boolean" and value is not None:
                out[name] = value == "true"
            elif node.tag in ("int", "long") and value is not None:
                out[name] = int(value)
            elif node.tag == "float" and value is not None:
                number = float(value)
                out[name] = number if math.isfinite(number) else None
    return out


def parse_keyboard(output):
    """From `mInputShown=` and the keyboard's InsetsSource line: whether it is up, and where it starts."""
    shown = "mInputShown=true" in output
    frame = re.search(r"type=(?:ITYPE_IME|ime)\b[^\n]*?frame=\[\d+,(\d+)\]", output)
    return {"shown": shown, "top": int(frame[1]) if shown and frame else None}


class Pixels:
    """What was on screen, from `screencap`: `width`, `height` and the color at each point."""

    def __init__(self, width, height, data):
        self.width = width
        self.height = height
        self._data = data  # RGBA, a row after another

    def rgb(self, x, y):
        """(red, green, blue) at a point, in the coordinates of element bounds."""
        if not (0 <= x < self.width and 0 <= y < self.height):
            raise CtlError(f"No pixel at {x},{y} on a {self.width} x {self.height} screen")
        at = (y * self.width + x) * 4
        return tuple(self._data[at : at + 3])


def parse_screencap(raw):
    """The output of `screencap`: width, height and format (and on some versions a color space), then the pixels."""
    if len(raw) >= 12:
        width, height, form = struct.unpack_from("<III", raw)
        header = len(raw) - width * height * 4
        if form == 1 and header in (12, 16):  # 1 is RGBA, 8 bits each
            return Pixels(width, height, raw[header:])
    raise CtlError("screencap returned no pixels it can read; some screens do not allow captures")


def guard_matches(rule, element):
    if rule.get("id") is None and rule.get("text") is None:
        return False
    if rule.get("id") is not None and element.id != rule["id"]:
        return False
    if rule.get("text") is not None:
        wanted = rule["text"].lower()
        if wanted not in (element.text.lower(), element.desc.lower()) and wanted != (element.hint.lower() or None):
            return False
    return True


# `only`, where an action takes it, lists the packages it may act on (a plugin's own app).
# Without it, as from the command line, an action goes to whatever is in front.
def _refuse_others(found, only):
    raise CtlError(f"Refused: {found or 'something else'} is on screen, not {' or '.join(only)}. A plugin acts only on its own app.")


def _number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return math.nan


def _whole(number):
    """The nearest integer, halves going up."""
    return math.floor(number + 0.5)


def _listed(value):
    if value is None:
        return []
    return [value] if isinstance(value, str) else list(value)


class Driver:
    def __init__(self, device, helper, yes=False, guards_for=None, cache_dir=None):
        """
        device      from connect()
        helper      the resident helper (helper.py), which looks at the screen, taps and sets text
        yes         allow actions that a plugin guards
        guards_for  (package) -> [{"id"?, "text"?, "fragment"?, "reason"?}]
        """
        self.device = device
        self.helper = helper
        self.yes = yes
        self.guards_for = guards_for or (lambda package: [])
        self.cache_dir = Path(cache_dir) if cache_dir else cache_directory()
        self.typed_plain = []  # for each `type`: whether its field was seen not to be a password field

    def shell(self, command_line, **options):
        return self.device.shell(command_line, **options)

    # ---- looking -------------------------------------------------------------

    def focus(self):
        out = self.shell("dumpsys window | grep -E 'mCurrentFocus=' || true")
        # Several displays can each have a line; take the first one that names a window.
        m = re.search(r"mCurrentFocus=Window\{\S+ \S+ ([^\s}]+)\}", out)
        if not m:
            return {"package": None, "window": None}
        package, slash, activity = m[1].partition("/")
        if not (slash and activity):
            return {"package": None, "window": m[1]}
        return {"package": package, "window": package + activity if activity.startswith(".") else activity}

    def require_unlocked(self):
        """Fail at once if the screen cannot be looked at or touched, rather than time out later."""
        out = self.shell(
            "dumpsys power | grep -m1 -E 'mWakefulness=' || echo; dumpsys window | grep -m1 isKeyguardShowing || echo"
        )
        if "isKeyguardShowing=true" in out:
            raise Locked("The phone is locked. Unlock it by hand, then run the command again.")
        if "mWakefulness=" in out and "mWakefulness=Awake" not in out:
            raise Locked("The phone's screen is off. Wake it (`press wake`) and unlock it, then run the command again.")

    def require_front(self, only):
        """Fail unless keys and gestures would go to one of these packages."""
        if not only:
            return
        focus = self.focus()
        package, window = focus["package"], focus["window"]
        # An app's own pop-up menu has the focus under a name without a package.
        if not package and window and window.startswith("PopupWindow:"):
            out = self.shell("dumpsys window | grep -m1 -E 'mFocusedApp=' || true")
            m = re.search(r"mFocusedApp=ActivityRecord\{\S+ \S+ ([\w.]+)/", out)
            package = m[1] if m else None
        if package not in only:
            _refuse_others(package or window, only)

    def status(self):
        out = self.shell(
            "getprop ro.product.model; getprop ro.build.version.release; getprop ro.build.version.sdk; "
            "dumpsys power | grep -m1 -E 'mWakefulness=' || echo; dumpsys window | grep -m1 isKeyguardShowing || echo"
        )
        model, android, sdk, power, keyguard = ([line.strip() for line in out.split("\n")] + [""] * 5)[:5]
        return {
            "serial": self.device.serial,
            "model": model,
            "android": android,
            "sdk": int(sdk) if sdk.isdigit() else None,
            "screenOn": "Awake" in power,
            "locked": "isKeyguardShowing=true" in keyguard,
            "focus": self.focus(),
            "keyboard": self.keyboard()["shown"],
        }

    def screen(self, package=None):
        """The foreground app's live fragments; with a package, that app's, in front or not. If Android cannot dump
        them, that is an error for the app in front; for another, `dumpFailed` says why none are listed."""
        if package:
            check_package(package)
        self.require_unlocked()

        # One app's activities only. `dumpsys activity top` goes through many apps', and on a phone where some do not
        # answer, it can run out of time before reaching the one wanted.
        def activities(name):
            return self.shell(f"dumpsys activity {quote(name)}") if name else ""

        if package:
            with ThreadPoolExecutor(max_workers=1) as pool:  # both at once
                dumping = pool.submit(activities, package)
                focus = self.focus()
                dump = dumping.result()
        else:
            focus = self.focus()
            dump = activities(focus["package"])
        wanted = package or focus["package"]
        mine = [a for a in parse_activities(dump) if a["package"] == wanted]
        activity = next((a for a in mine if a["resumed"]), mine[-1] if mine else None)
        foreground = bool(wanted) and focus["package"] == wanted
        failure = dump_failure(dump, mine)
        if failure and foreground:  # an empty list would say that nothing is showing
            raise CtlError(f"Cannot read the fragments of {wanted}, Android's dump of it failed: {failure}")
        shown = activity if activity and not failure else None  # a dump cut off lists only some fragments
        return {
            "package": wanted,
            "foreground": foreground,
            "focus": focus,
            "activity": activity["activity"] if activity else None,
            **(summarize(shown) if shown else {"resumed": [], "screen": []}),
            "fragments": shown["fragments"] if shown else [],
            **({"dumpFailed": failure} if failure else {}),
        }

    def ui(self, quiet_ms=None):
        """The elements on screen. `quiet_ms` is how long without a UI event the helper waits for first."""
        self.require_unlocked()
        held = self.helper.dump(**({} if quiet_ms is None else {"quiet": quiet_ms}))
        ui = Snapshot.from_xml(held["xml"], held.get("hints", ()))
        ui.dump = held["id"]
        ui.seq = held["seq"]
        return ui

    def keyboard(self):
        return parse_keyboard(
            self.shell(
                "dumpsys input_method | grep -m1 mInputShown || true; "
                "dumpsys window | grep -m1 -E 'InsetsSource.*type=(ITYPE_IME|ime) .*visible=true' || true"
            )
        )

    def hide_keyboard(self, only=None):
        """Close the keyboard if it is up. (A blind Back would leave the screen when it is not.)"""
        self.require_unlocked()
        if not self.keyboard()["shown"]:
            return {"hidden": False}
        self.require_front(only)
        self.shell("input keyevent KEYCODE_BACK")
        self.wait_for(lambda: not self.keyboard()["shown"], timeout=5, what="the keyboard to close")
        time.sleep(0.3)  # the app lays itself out again
        return {"hidden": True}

    # ---- refs ----------------------------------------------------------------

    def ref_file(self):
        serial = re.sub(r"[^\w.-]", "_", self.device.serial, flags=re.A)
        return self.cache_dir / f"refs-{serial}.json"

    def snapshot(self):
        """A snapshot whose refs later commands may use."""
        ui = self.ui()
        self.cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(self.ref_file(), json.dumps({e.ref: signature(e) for e in ui.elements}))
        return ui

    def saved_ref(self, ref):
        try:
            refs = json.loads(self.ref_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise CtlError("No snapshot to take refs from; run `snapshot` first.") from None
        if not refs.get(ref):
            raise CtlError(f"No {ref} in the last snapshot; run `snapshot` again.")
        return refs[ref]

    def resolve(self, ui, target):
        """The one element a target means on this snapshot. Stale refs fail on purpose."""
        t = parse_target(target)
        # An element carries a ref too, but it numbers the dump it came from, not the saved one.
        if is_element(t):
            saved, ref = signature(t), ref_of(t)
        elif t.get("ref"):
            saved, ref = self.saved_ref(t["ref"]), t["ref"]
        else:
            return ui.one(target)
        hits = [e for e in ui.elements if signature(e) == saved]
        if not hits:
            raise CtlError(f"Stale {ref or 'element'}: the screen changed since it was read. Run `snapshot` again.")
        return next((e for e in hits if e.ref == ref), hits[0])

    # ---- acting --------------------------------------------------------------

    def check_guards(self, ui, point):
        if self.yes:
            return
        under = ui.at(point)
        for package in dict.fromkeys(e.package for e in under):
            resumed = None
            for rule in self.guards_for(package):
                if not any(e.package == package and guard_matches(rule, e) for e in under):
                    continue
                if rule.get("fragment"):
                    if resumed is None:
                        shown = self.screen(package)
                        if "dumpFailed" in shown:  # the guard may apply, so do not tap
                            raise CtlError(f"Cannot check a guard, Android's dump of {package} failed: {shown['dumpFailed']}")
                        resumed = shown["resumed"]
                    if rule["fragment"] not in resumed:
                        continue
                raise CtlError(f"Refused: {rule.get('reason') or 'a plugin guards this control'}. Pass --yes if that is intended.")

    def tappable(self, target, only=None):
        """The element a tap should go to (enabled, not under the keyboard, not guarded) and the dump it is in."""

        def look():
            ui = self.ui()
            # Say who is there, rather than "not on screen", when it is another app altogether.
            if only and not any(e.package in only for e in ui.all):
                _refuse_others(ui.all[0].package if ui.all else None, only)
            element = self.resolve(ui, target)
            if only and element.package not in only:
                _refuse_others(element.package, only)
            return ui, element

        ui, element = look()
        top = self.keyboard()["top"]
        if top is not None and element.center[1] >= top:
            self.hide_keyboard(only)  # otherwise the tap would press a key
            ui, element = look()
        if ui.disabled(element):
            raise CtlError(f"Disabled: {show_target(target)}")
        self.check_guards(ui, element.center)
        return ui, element

    def touch(self, look):
        """Tap where `look` says, as (ui, element, point), after the checks it makes. The tap happens only if the
        screen under the point is still as those checks saw it; otherwise look again. With no `ui`, nothing was
        checked, and the tap is a plain one."""
        for _ in range(3):
            ui, element, point = look()
            if ui is None:
                self.shell(f"input tap {point[0]} {point[1]}")
                return element, point
            if self.helper.tap(ui.dump, point):
                return element, point
            time.sleep(0.2)
        raise CtlError("Not tapped: the screen kept changing under that point")

    def tap(self, x, y):
        numbers = [_number(x), _number(y)]
        if not all(math.isfinite(n) and n >= 0 for n in numbers):
            raise CtlError("tap needs two coordinates")
        point = [_whole(n) for n in numbers]
        self.require_unlocked()

        def look():
            if self.yes:
                return None, None, point  # nothing to check, so nothing to read
            ui = self.ui()
            self.check_guards(ui, point)
            return ui, None, point

        self.touch(look)
        return {"tapped": point}

    def click(self, target, only=None):
        def look():
            ui, element = self.tappable(target, only)
            return ui, element, element.center

        element, _ = self.touch(look)
        return {"clicked": describe_element(element)}

    def press(self, *keys, only=None):
        if not keys:
            raise CtlError("press needs a key")
        codes = [key_code(k) for k in keys]
        if not set(codes) <= {"KEYCODE_WAKEUP", "KEYCODE_SLEEP"}:  # the power of the screen can always be changed
            self.require_unlocked()
        self.require_front(only)
        self.shell(f"input keyevent {' '.join(codes)}")
        return {"pressed": codes}

    def clear_field(self, length):
        try:
            self.shell("input keycombination KEYCODE_CTRL_LEFT KEYCODE_A && input keyevent KEYCODE_DEL")
        except CtlError:
            # Before `keycombination`: go to the end and delete backwards.
            deletes = " ".join(["KEYCODE_DEL"] * min(length + 2, 500))
            self.shell(f"input keyevent KEYCODE_MOVE_END {deletes}")

    def type(self, target, text, append=False, submit=False, only=None):
        """Type into a field (replacing its contents unless `append`), or into the focused one when target is None.
        The helper sets a named field's text directly, in any characters."""
        self.typed_plain.append(False)
        direct = target is not None
        if not direct:
            input_text_chunks(text)  # fail before touching anything
            self.require_unlocked()
        field = None
        if target is not None:

            def look():
                ui, element = self.tappable(target, only)
                return ui, element, element.center

            field, _ = self.touch(look)
            self.typed_plain[-1] = not field.password
            time.sleep(0.3)
        self.require_front(only)  # keys go to whatever is in front by now
        done = None
        if direct:
            wanted = {"package": field.package, "class": field.class_name, "id": field.resource_id}
            done = self.helper.set_text({"text": text, "append": append, **wanted})
        if not (done and done["ok"]):
            try:
                chunks = input_text_chunks(text)
            except CtlError as err:
                if done:
                    raise CtlError(f"The helper could not set the text ({done.get('reason')}), and {err}") from None
                raise
            if field and not append:
                self.clear_field(field.raw_length)
            for chunk in chunks:
                self.shell(f"input text {quote(chunk)}")

        # Read the field back: `input text` can lose characters, and a field can change what it is given.
        verified = None
        if field and text:
            after = self.ui()
            now = next((e for e in after.elements if e.focused and e.class_name == field.class_name), None)
            if not now and field.id:
                now = after.find({"id": field.id})
            if not now:
                raise CtlError("Typed, but the field could not be read back; check the screen.")
            if not now.password:
                verified = text in now.text if append else now.text == text
                if not verified:
                    shown, wanted = (json.dumps(v, ensure_ascii=False) for v in (now.text, text))
                    raise CtlError(f"Typed, but the field shows {shown} instead of {wanted}.")
        if submit:
            self.require_front(only)
            self.shell("input keyevent KEYCODE_ENTER")
        return {"typed": "(password)" if field and field.password else text, "verified": verified, "submitted": submit}

    def swipe(self, x1=None, y1=None, x2=None, y2=None, ms=300):
        numbers = [_number(v) for v in (x1, y1, x2, y2, ms)]
        if not all(math.isfinite(n) and n >= 0 for n in numbers):
            raise CtlError("swipe needs x1 y1 x2 y2 [milliseconds]")
        self.require_unlocked()
        self.shell(f"input swipe {' '.join(str(_whole(n)) for n in numbers)}")
        return {"swiped": [int(n) if n.is_integer() else n for n in numbers]}

    def scroll(self, direction="down", target=None, only=None):
        """`down` brings content further down into view. Scrolls the largest scrollable area unless told which."""
        if direction not in ("up", "down", "left", "right"):
            raise CtlError("scroll takes up, down, left or right")
        ui = self.ui()

        def area(e):
            return (e.bounds[2] - e.bounds[0]) * (e.bounds[3] - e.bounds[1])

        if target:
            box = self.resolve(ui, target)
        else:
            box = max([e for e in ui.elements if e.scrollable] or ui.all, key=area, default=None)
        if not box:
            raise CtlError("Nothing on screen to scroll")
        if only and box.package not in only:
            _refuse_others(box.package, only)
        x1, y1, x2, y2 = box.bounds
        cx, cy = box.center
        dx = _whole((x2 - x1) * 0.35)
        dy = _whole((y2 - y1) * 0.35)
        path = {
            "down": (cx, cy + dy, cx, cy - dy),
            "up": (cx, cy - dy, cx, cy + dy),
            "right": (cx + dx, cy, cx - dx, cy),
            "left": (cx - dx, cy, cx + dx, cy),
        }[direction]
        self.swipe(*path, 300)
        return {"scrolled": direction, "in": box.id or box.class_name}

    # ---- waiting -------------------------------------------------------------

    def wait_for(self, fn, timeout=30, interval=0.3, what="condition", pause=None):
        """Poll until `fn` returns something truthy; its errors count as "not yet", except that the phone is
        locked. `pause`, given the seconds left, replaces the sleep between tries."""
        end = time.monotonic() + timeout
        while True:
            try:
                value = fn()
                if value:
                    return value
                last = None
            except Locked:
                raise
            except Exception as err:
                last = str(err)
            left = end - time.monotonic()
            if left <= 0:
                self.require_unlocked()  # say so, if that is why
                detail = f" (last error: {last})" if last else ""
                raise CtlError(f"Timed out after {timeout:g} s waiting for {what}{detail}", exit_code=124)
            if pause:
                pause(left)
            else:
                time.sleep(interval)

    def wait(self, text=None, id=None, fragment=None, activity=None, gone=False, package=None, timeout=30, interval=0.3):
        """All criteria hold in one look; with `gone`, none of them does. Each takes a string or a list."""
        text, ids, fragment, activity = map(_listed, (text, id, fragment, activity))
        needs_screen = bool(fragment or activity)
        needs_ui = bool(text or ids)
        if not (needs_screen or needs_ui):
            raise CtlError("wait: give at least one --text, --id, --fragment or --activity")
        what = ", ".join(
            [f'text "{v}"' for v in text]
            + [f"id {v}" for v in ids]
            + [f"fragment {v}" for v in fragment]
            + [f"activity {v}" for v in activity]
        ) + (" to be gone" if gone else "")
        start = time.monotonic()
        # Waiting on the screen alone, the helper can say when it changes instead of our looking every so often.
        watch = not needs_screen
        seq = None

        def pause(left):
            changed = None
            if seq is not None:
                changed = self.helper.changed(seq, round(min(max(interval, 1), left) * 1000))
            # After an event, a moment so that a busy screen is not read without end.
            time.sleep(interval if changed is None else 0.05)

        def look():
            nonlocal seq
            found = []

            def undecided():
                return not any(found) if gone else all(found)

            if needs_screen:
                s = self.screen(package)
                window = s["focus"]["window"]
                found.extend(s["foreground"] and f in s["resumed"] for f in fragment)
                found.extend(window == a or bool(window and window.endswith(f".{a}")) for a in activity)
            # The UI dump is slow, so skip it when the quick checks already decide.
            if needs_ui and undecided():
                # Something awaited counts as soon as it shows; that it has gone, only on a quiet screen.
                ui = self.ui(quiet_ms=None if gone else 0)
                seq = ui.seq
                found.extend(ui.contains_text(v) for v in text)
                found.extend(ui.has({"id": v}) for v in ids)
            return undecided()

        self.wait_for(look, timeout=timeout, interval=interval, what=what, pause=pause if watch else None)
        return {"gone" if gone else "found": True, "seconds": round(time.monotonic() - start, 1)}

    # ---- logs, screen, camera ------------------------------------------------

    def log_mark(self):
        """The device's clock, in the form `logs --since` takes."""
        return self.shell("date '+%m-%d %H:%M:%S.%3N'").strip()

    def logs(self, tags=None, grep=None, since=None, package=None, crash=False, limit=500):
        args = ["logcat", "-d", "-v", "threadtime"]
        if since:
            if not re.fullmatch(r"\d\d-\d\d \d\d:\d\d:\d\d\.\d+", since, re.A):
                raise CtlError("--since takes a time from `logs mark`, like '11-29 14:03:12.000'")
            args += ["-T", quote(since)]
        if crash:
            args += ["-b", "crash"]
        if package:
            pid = self.pid(package)
            if not pid:
                raise CtlError(f"{package} is not running, so it has no process id to filter logs by")
            args.append(f"--pid={pid}")
        if tags:
            args += ["-s", *(quote(f"{tag}:*") for tag in _listed(tags))]
        lines = [line for line in self.shell(" ".join(args)).split("\n") if line and not line.startswith("--------- ")]
        if grep:
            pattern = re.fullmatch(r"/(.*)/", grep)
            if pattern:
                try:
                    wanted = re.compile(pattern[1], re.I)
                except re.error as err:
                    raise CtlError(f"--grep: bad regular expression: {err}") from None
                lines = [line for line in lines if wanted.search(line)]
            else:
                lines = [line for line in lines if grep in line]
        return {"total": len(lines), "lines": lines[-int(limit) :]}

    def screenshot(self, path=None):
        self.require_unlocked()
        path = path or f"screenshot-{int(time.time() * 1000)}.png"
        png = self.device.exec_out("screencap -p", binary=True)
        if png[1:4] != b"PNG":
            raise CtlError("screencap did not return a PNG")
        target = Path(path).absolute()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(png)
        return {"saved": str(path), "bytes": len(png)}

    def pixels(self):
        self.require_unlocked()
        return parse_screencap(self.device.exec_out("screencap", binary=True))

    def camera_clients(self):
        out = self.shell("dumpsys media.camera")
        return list(dict.fromkeys(re.findall(r"Client Package Name: ([\w.]+)", out, re.A)))

    # ---- apps ----------------------------------------------------------------

    def pid(self, package):
        words = self.shell(f"pidof {check_package(package)} || true").split()
        return int(words[0]) if words and words[0].isdigit() else None

    def app_info(self, package):
        out = self.shell(f"dumpsys package {check_package(package)}")
        if f"Package [{package}]" not in out:
            return {"package": package, "installed": False}

        def field(pattern):
            m = re.search(pattern, out)
            return m[1] if m else None

        code = field(r"versionCode=(\d+)")
        return {
            "package": package,
            "installed": True,
            "versionName": field(r"versionName=(\S+)"),
            "versionCode": int(code) if code else None,
            "debuggable": bool(re.search(r"flags=\[[^\]]*\bDEBUGGABLE\b", out)),
            "pid": self.pid(package),
        }

    def launch(self, package, timeout=15):
        check_package(package)
        self.require_unlocked()
        out = self.shell(f"cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.LAUNCHER {package}")
        component = out.strip().split("\n")[-1]
        if not component.startswith(f"{package}/"):
            raise CtlError(f"{package} is not installed or has no launcher activity")
        self.shell(f"am start -a android.intent.action.MAIN -c android.intent.category.LAUNCHER -n {quote(component)}")

        def in_front():
            self.require_unlocked()
            return self.focus()["package"] == package

        self.wait_for(in_front, timeout=timeout, what=f"{package} to come to the front")
        return {"launched": component}

    def stop(self, package):
        self.shell(f"am force-stop {check_package(package)}")
        return {"stopped": package}

    def restart(self, package):
        check_package(package)
        self.require_unlocked()  # before the app is stopped
        self.stop(package)
        return self.launch(package)

    def install(self, apk):
        """Replaces the app and keeps its data. Never uninstalls."""
        out = self.device.adb(["install", "-r", "-t", apk], timeout=300)
        if "Success" not in out:
            raise CtlError(f"install failed: {out.strip()}")
        return {"installed": apk}

    # ---- pictures and files --------------------------------------------------

    def add_picture(self, file, subpath, ahead=0):
        """Copy `file`, a picture on this computer, into the phone's gallery, as `subpath` (folders and file name) inside
        the pictures folder, replacing what has that name. It is dated by the phone's clock, `ahead` seconds later. Returns
        its `path` on the phone and its `date`, a datetime in the phone's time zone. (A picture that records its own
        date, as camera photos do, is shown with that one.) It is temporary: the resident helper removes it when it next
        starts or exits."""
        path = picture_path(subpath)
        self._add_media(file, path, ahead, "images/media", "the gallery does not list it as a picture")
        shown = self.shell(f"date -r {path} +%Y-%m-%dT%H:%M:%S").strip()
        return {"path": path, "date": datetime.fromisoformat(shown)}

    def add_file(self, file, subpath):
        """Copy `file`, any file on this computer, such as a PDF, to the phone, as `subpath` (folders and file name) inside
        the files folder, where the system file picker finds it. The name gets a random ending, `report-3f9a2c1d.pdf` for
        `report.pdf`, so that no other file on the phone has it. It is dated now, by the phone's clock. Returns its `path`
        on the phone and its `name`. It is temporary: the resident helper removes it when it next starts or exits."""
        folder, _, name = file_path(subpath).rpartition("/")
        given = PurePosixPath(name)
        name = f"{given.stem}-{os.urandom(4).hex()}{given.suffix}"
        path = f"{folder}/{name}"
        self._add_media(file, path, 0, "file", "the phone's index of files does not list it")
        return {"path": path, "name": name}

    def _add_media(self, file, path, ahead, collection, unlisted):
        source = Path(file)
        if not source.is_file():
            raise CtlError(f"No such file: {file}")
        self.helper.require()  # first, as a helper that starts removes what it finds
        if self.shell(f"[ -d {path} ] && echo yes || true").strip():  # `push` would put the file inside it
            raise CtlError(f"{path} is a folder; end the path with a file name")
        self.shell(f"mkdir -p {path.rpartition('/')[0]}")
        date = int(self.shell("date +%s")) + int(ahead)
        with tempfile.TemporaryDirectory() as directory:
            copy = shutil.copyfile(source, Path(directory) / "copy")  # the caller's file keeps its date
            os.utime(copy, (date, date))
            self.device.adb(["push", str(copy), path], timeout=300)  # keeps the date
        # Until it is scanned, a pushed file stays "pending", which hides it from other apps.
        self.shell(f"content call --uri content://media --method scan_file --arg {path}")
        listed = self.shell(
            f"content query --uri content://media/external/{collection} --projection is_pending --where "
            + quote(f"_data='{path}'")
        )
        if "is_pending=0" not in listed:
            raise CtlError(f"Copied to {path}, but {unlisted}")

    def remove_pictures(self, subpath):
        """Delete a picture `add_picture` added, or a folder of them, from the gallery and the phone."""
        return self._remove_media(picture_path(subpath), subpath)

    def remove_files(self, subpath):
        """Delete a file `add_file` added, or a folder of them, from the phone."""
        return self._remove_media(file_path(subpath), subpath)

    def _remove_media(self, path, subpath):
        inside = f"{path}/"
        # By comparing text, not by a pattern, in which "_" would match other names too.
        self.shell(
            "content delete --uri content://media/external/file --where "
            + quote(f"_data='{path}' OR substr(_data,1,{len(inside)})='{inside}'")
        )
        # What the index did not list, then the folders above that this leaves empty, up to the tool's own folder.
        above = [path.rsplit("/", n)[0] for n in range(1, str(subpath).count("/") + 2)]
        self.shell(f"rm -rf {path}; rmdir {' '.join(above)} 2>/dev/null || true")
        return {"removed": path}

    def pick_picture(self, date, package, timeout=20):
        """In the system photo picker, which `package` has just opened, pick the picture of this date, such as the one
        `add_picture` gave, and wait until the app is in front again. The picture is known by its label alone, as the
        picker may not allow a screen capture. So give it a date no other picture has: if several have it, or none within
        `timeout` seconds, nothing is picked and the picker is closed."""
        label = picker_label(date)

        def labelled(element):
            # Some Android versions put a narrow space before AM and PM.
            return " ".join(element.desc.split()) == label

        # Some pickers return at once; others select the picture and wait for their button.
        self._pick(
            PHOTO_PICKERS, "photo picker", package, labelled, timeout,
            missing=f"{label!r} in the photo picker",
            several=f"Several pictures are labelled {label!r}",
            buttons=("Done", "Add", "Add (1)"),
        )  # fmt: skip
        return {"picked": label}

    def pick_file(self, subpath, package, timeout=20):
        """In the system file picker, which `package` has just opened, pick the file `add_file` added, now at `subpath`
        inside the files folder, and wait until the app is in front again. Its name is searched for among the recent files,
        wherever the picker opened. If it is not in the files folder, if several files shown have the name, or none within
        `timeout` seconds, nothing is picked and the picker is closed. The phone needs English."""
        path = file_path(subpath)
        name = path.rpartition("/")[2]

        def search(only):
            # The search covers the whole phone, so only a name that is in the files folder is searched for.
            if not self.shell(f"[ -f {path} ] && echo yes || true").strip():
                raise CtlError(f"No file {path} on the phone; pick the name `add_file` returned")

            def press(target):
                self.wait_for(lambda: self.ui().find(target), timeout=timeout, what=f"{show_target(target)} in the file picker")
                self.click(target, only=only)

            press({"text": "Show roots"})
            press({"id": "title", "text": "Recent"})
            press({"id": "option_menu_search"})
            field = {"id": "search_src_text"}
            self.wait_for(lambda: self.ui().find(field), timeout=timeout, what="the file picker's search field")
            self.type(field, name, only=only)

        self._pick(
            FILE_PICKERS, "file picker", package, lambda e: e.id == "title" and e.text == name, timeout,
            missing=f"a file named {name!r} in the file picker",
            several=f"Several files are named {name!r}",
            prepare=search,
            backs=4,  # to close the keyboard, the search, then the picker
        )  # fmt: skip
        return {"picked": path}

    def _pick(self, pickers, picker, package, wanted, timeout, missing, several, prepare=None, buttons=(), backs=1):
        """Tap the one element `wanted` in a system picker, and wait for `package` to be in front again."""
        only = [package, *pickers]

        def in_picker():
            return self.focus()["package"] in pickers

        def found():
            return [e for e in self.ui().elements if e.package in pickers and wanted(e)]

        self.wait_for(in_picker, timeout=15, what=f"the {picker}")
        try:
            if prepare:
                prepare(only)
            hits = self.wait_for(found, timeout=timeout, interval=1, what=missing)
            if len(hits) > 1:
                raise CtlError(f"{several}, so none was picked")
            self.click(hits[0], only=only)
        except Exception:
            for n in range(backs):
                if n:
                    time.sleep(1)
                if not in_picker():
                    break
                self.press("back", only=only)
            raise

        def returned():
            if self.focus()["package"] == package:
                return True
            if buttons and in_picker():
                ui = self.ui()
                button = next((b for b in (ui.find({"text": t}) for t in buttons) if b), None)
                if button:
                    self.click(button, only=only)

        self.wait_for(returned, timeout=15, interval=1, what=f"the {picker} to return to {package}")

    # Private files of a debuggable app.
    def list_files(self, package, directory="."):
        if not re.fullmatch(r"[\w./-]+", directory, re.A) or ".." in directory.split("/") or directory.startswith("/"):
            raise CtlError(f"Bad directory: {directory}")
        return [name for name in self.shell(f"run-as {check_package(package)} ls {directory}").split("\n") if name]

    def prefs(self, package, file, keys):
        """Chosen keys of a shared preferences file. The filtering runs on the device, so other values in the file
        (which may be private keys) never leave it."""
        if not _NAME_RE.fullmatch(file):
            raise CtlError(f"Bad preferences file name: {file}")
        if not isinstance(keys, (list, tuple)) or not keys or not all(_NAME_RE.fullmatch(k) for k in keys):
            raise CtlError("Name the preference keys to read")
        name = f"{file}.xml"
        if name not in self.list_files(package, "shared_prefs"):
            return {}
        pattern = 'name="(' + "|".join(k.replace(".", "\\.") for k in keys) + ')"'
        return parse_prefs(self.shell(f"run-as {package} grep -E {quote(pattern)} shared_prefs/{name} || true"))
