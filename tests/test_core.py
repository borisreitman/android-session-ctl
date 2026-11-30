"""No phone needed: parsers, matching, guards, options and plugin loading."""

import contextlib
import io
import json
import os
import shlex
import struct
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from android_session_ctl.adb import CtlError, choose_device, parse_devices, quote, run
from android_session_ctl.asc import AppSession
from android_session_ctl.cli import main, parse_global, parse_options
from android_session_ctl.devices import Devices
from android_session_ctl.driver import (
    _FILES, _PICTURES, Driver, check_package, guard_matches, input_text_chunks, key_code, parse_keyboard, parse_prefs,
    parse_screencap, picker_label,
)  # fmt: skip
from android_session_ctl.fragments import parse_activities, summarize
from android_session_ctl.helper import SOURCE
from android_session_ctl.plugins import Plugins, add_plugin_dir, set_plugin_package
from android_session_ctl.ui import REDACTED, Snapshot, describe_element, signature

SAMPLE = Path(__file__).parent.parent / "sample-app" / "automation"


def temp(case, name):
    directory = tempfile.TemporaryDirectory(prefix=f"asc-{name}-")
    case.addCleanup(directory.cleanup)
    return directory.name


def node(children="", **attrs):
    every = {
        "text": "", "resource-id": "", "class": "android.widget.TextView", "package": "com.example.app", "content-desc": "",
        "enabled": "true", "clickable": "false", "password": "false", "focused": "false", "scrollable": "false",
        "bounds": "[0,0][100,100]",
    }  # fmt: skip
    every.update({("resource-id" if k == "rid" else "class" if k == "cls" else k): v for k, v in attrs.items()})
    opening = "<node " + " ".join(f'{k}="{v}"' for k, v in every.items())
    return f"{opening}>{children}</node>" if children else f"{opening} />"


XML = "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?><hierarchy rotation=\"0\">{}</hierarchy>UI hierchary dumped to: /dev/tty".format(
    node(
        cls="android.widget.FrameLayout",
        bounds="[0,0][720,1600]",
        children=node(rid="com.example.app:id/title", text="Tom &amp; &quot;Jerry&quot; &gt; 1&#10;two", bounds="[0,0][720,100]")
        + node(
            rid="com.example.app:id/row",
            clickable="true",
            enabled="false",
            bounds="[0,100][720,200]",
            children=node(text="Row label", bounds="[10,110][300,190]"),
        )
        + node(rid="com.example.app:id/pin", text="1234", password="true", cls="android.widget.EditText", bounds="[0,200][720,300]")
        + node(rid="com.example.app:id/ok", text="OK", clickable="true", bounds="[0,300][360,400]")
        + node(text="OK", clickable="true", bounds="[360,300][720,400]")
        + node(rid="com.example.app:id/empty", bounds="[0,0][0,0]"),
    )
)


class FakeDevice:
    """Records what would touch the screen, not the queries."""

    serial = "TEST"

    def __init__(self):
        self.sent = []
        self.xml = XML

    def shell(self, command, **options):
        if command.startswith("input "):
            self.sent.append(command)
        return ""


class FakeHelper:
    """Reads the fake device's screen; its taps are recorded as "tap x y"."""

    def __init__(self, device):
        self.device = device

    def dump(self, **options):
        return {"xml": self.device.xml, "id": "1", "seq": 1}

    def require(self):
        pass

    def tap(self, dump, point):
        self.device.sent.append(f"tap {point[0]} {point[1]}")
        return True

    def set_text(self, field):
        return {"ok": False, "reason": "not here"}

    def changed(self, after, timeout_ms):
        return None

    def kept_awake(self):
        return contextlib.nullcontext()


def make_driver(case, **options):
    device = FakeDevice()
    return Driver(device, FakeHelper(device), cache_dir=temp(case, "cache"), **options), device.sent


class UiDump(unittest.TestCase):
    def test_elements_entities_passwords_tree(self):
        ui = Snapshot.from_xml(XML)
        self.assertEqual(ui.find("title").text, 'Tom & "Jerry" > 1\ntwo')
        self.assertEqual(ui.find("pin").text, REDACTED)
        self.assertNotIn("1234", json.dumps([describe_element(e) for e in ui.elements]))
        self.assertNotIn("1234", repr(ui.elements))
        self.assertEqual(ui.find("Row label").parent.id, "row")
        self.assertIsNone(ui.find("empty"), "zero-sized elements are not listed")
        self.assertTrue(ui.contains_text("jerry"))
        with self.assertRaisesRegex(CtlError, "Not a UI dump"):
            Snapshot.from_xml("ERROR: could not get idle state.")
        with self.assertRaisesRegex(CtlError, "cut short"):
            Snapshot.from_xml(XML[:200])
        self.assertEqual(Snapshot.from_xml('<hierarchy rotation="0" />').elements, [])

    def test_single_quoted_attributes(self):
        xml = """<hierarchy><node resource-id="a:id/q" text='it&apos;s "quoted" > x' bounds="[0,0][9,9]" /></hierarchy>"""
        self.assertEqual(Snapshot.from_xml(xml).find("q").text, """it's "quoted" > x""")

    def test_characters_an_xml_parser_would_refuse(self):
        def text(written):
            return Snapshot.from_xml(f'<hierarchy><node text="{written}" bounds="[0,0][9,9]" /></hierarchy>').elements[0].text

        self.assertEqual(text("&#128512;"), "😀")
        self.assertEqual(text("a&#55357;&#56832;b"), "a😀b", "as two UTF-16 halves")
        self.assertEqual(text("&#65;&#55357;&#56832;"), "A😀")
        self.assertEqual(text("x&#1;&#55357;y"), "x��y")
        self.assertEqual(text("x\x01y"), "x�y")
        self.assertEqual(text("&amp;#55357;"), "&#55357;", "text that only looks like a reference")

    def test_targets(self):
        ui = Snapshot.from_xml(XML)
        self.assertEqual(ui.one("ok").id, "ok")
        self.assertEqual(ui.one("com.example.app:id/ok").id, "ok")
        with self.assertRaisesRegex(CtlError, "2 elements match"):
            ui.one("OK")
        self.assertEqual(ui.one({"id": "ok", "text": "OK"}).id, "ok")
        with self.assertRaisesRegex(CtlError, "Not on screen"):
            ui.one("nothing")
        with self.assertRaisesRegex(CtlError, "Bad target"):
            ui.one({"name": "ok"})
        self.assertTrue(ui.disabled(ui.find("Row label")), "a label inside a disabled row")
        self.assertFalse(ui.disabled(ui.find("title")))


class Refs(unittest.TestCase):
    def test_usable_after_a_snapshot_refused_when_stale(self):
        d, sent = make_driver(self)
        with self.assertRaisesRegex(CtlError, "run `snapshot` first"):
            d.click("e1")
        ok = d.snapshot().find("ok")
        self.assertEqual(os.stat(d.ref_file()).st_mode & 0o777, 0o600)
        d.click(ok.ref)
        self.assertEqual(sent, ["tap 180 350"])
        d.device.xml = XML.replace('text="OK"', 'text="Cancel"')
        with self.assertRaisesRegex(CtlError, "Stale"):
            d.click(ok.ref)

    def test_an_element_as_a_target_means_that_element(self):
        def button(name, y):
            return node(rid=f"com.example.app:id/{name}", clickable="true", bounds=f"[0,{y}][100,{y + 100}]")

        def dump(*nodes):
            return f"<hierarchy>{''.join(nodes)}</hierarchy>"

        cancel, ok = button("cancel", 0), button("ok", 100)
        d, sent = make_driver(self)
        d.device.xml = dump(cancel, ok)

        held = d.ui().find("ok")  # e2, and no snapshot saved
        d.click(held)
        d.snapshot()  # saves e1 = cancel, e2 = ok
        d.device.xml = dump(ok, cancel)  # now ok is e1
        moved = d.ui().find("ok")
        d.click(moved)
        d.click(describe_element(moved))  # the printed form, as `click` returns it
        self.assertEqual(sent, ["tap 50 150"] * 3)

        # Looking an element up in another dump follows the element too.
        self.assertEqual(d.ui().find(held).id, "ok")

        d.device.xml = dump(cancel)
        with self.assertRaisesRegex(CtlError, "Stale"):
            d.click(held)
        self.assertIsNone(d.ui().find(held))
        self.assertEqual(len(sent), 3)


class Acting(unittest.TestCase):
    def test_disabled_controls_are_not_tapped(self):
        d, sent = make_driver(self)
        with self.assertRaisesRegex(CtlError, "Disabled"):
            d.click("Row label")
        self.assertEqual(sent, [])

    def test_guards_stop_click_and_tap_unless_yes(self):
        def guards_for(package):
            return [{"id": "ok", "reason": "it erases"}] if package == "com.example.app" else []

        d, sent = make_driver(self, guards_for=guards_for)
        with self.assertRaisesRegex(CtlError, "Refused: it erases"):
            d.click("ok")
        with self.assertRaisesRegex(CtlError, "Refused"):
            d.tap(100, 350)
        d.tap(500, 350)
        self.assertEqual(sent, ["tap 500 350"])
        allowed, sent = make_driver(self, guards_for=guards_for, yes=True)
        allowed.click("ok")
        self.assertEqual(sent, ["tap 180 350"])

    def test_coordinates(self):
        d, sent = make_driver(self, yes=True)
        d.tap("10.5", "20.4")
        self.assertEqual(sent, ["input tap 11 20"])
        for bad in ((None, 1), ("x", 1), (-1, 1), ("nan", 1)):
            with self.assertRaisesRegex(CtlError, "two coordinates"):
                d.tap(*bad)
        self.assertEqual(d.swipe("1", "2", "3", "4"), {"swiped": [1, 2, 3, 4, 300]})
        with self.assertRaisesRegex(CtlError, "swipe needs"):
            d.swipe("1")

    def test_a_locked_or_dark_phone_is_an_error_at_once(self):
        for state, why in (
            ("  mWakefulness=Awake\n  isKeyguardShowing=true", "phone is locked"),
            ("  mWakefulness=Asleep\n  isKeyguardShowing=false", "screen is off"),
        ):
            d, sent = make_driver(self)
            d.device.shell = lambda command, **o: state if "isKeyguardShowing" in command else (sent.append(command) or "")
            for action in (
                lambda: d.click("ok"),
                lambda: d.tap(1, 1),
                lambda: d.press("back"),
                lambda: d.swipe(1, 2, 3, 4),
                lambda: d.type(None, "x"),
                lambda: d.screen(),
                lambda: d.screenshot("never.png"),
                lambda: d.launch("com.example.app"),
                lambda: d.restart("com.example.app"),
                lambda: d.wait(text="row", timeout=60),
                lambda: d.wait_for(lambda: False, timeout=0),
            ):
                with self.assertRaisesRegex(CtlError, why) as caught:
                    action()
                self.assertEqual(caught.exception.exit_code, 1)
            self.assertEqual(sent, [], "nothing else was asked of the phone")
            d.press("wake")
            self.assertEqual(sent, ["input keyevent KEYCODE_WAKEUP"])

    def test_screen_asks_for_one_apps_activities_alone(self):
        d, _ = make_driver(self)
        asked = []

        def shell(command, **options):
            if "mCurrentFocus" in command:
                return "  mCurrentFocus=Window{1a u0 com.example.app/.MainActivity}"
            if command.startswith("dumpsys activity"):
                asked.append(command)
                return DUMPSYS
            return ""

        d.device.shell = shell
        for package in (None, "com.example.app"):  # the app in front, or the one named
            self.assertEqual(d.screen(package)["screen"], ["ListFragment"])
        self.assertEqual(asked, ["dumpsys activity com.example.app"] * 2)
        with self.assertRaisesRegex(CtlError, "Not a package name"):
            d.screen("top")

    def test_a_failed_dump_is_not_read_as_nothing_showing(self):
        head = "TASK 1:com.example.app id=1\n  ACTIVITY com.example.app/.MainActivity abc123 pid=42\n"
        for output, why in (
            (head + "    Failure while dumping the activity: java.io.IOException: Timeout\n", "IOException: Timeout"),
            ("\n*** SERVICE 'activity' DUMP TIMEOUT (10000ms) EXPIRED ***\n", "ran out of time"),
            (DUMPSYS + "*** SERVICE 'activity' DUMP TIMEOUT (10000ms) EXPIRED ***\n", "ran out of time"),
        ):
            front = "com.example.app"
            guard = {"id": "ok", "fragment": "HomeFragment"}
            d, sent = make_driver(self, guards_for=lambda package: [guard])

            def shell(command, **options):
                if "mCurrentFocus" in command:
                    return f"  mCurrentFocus=Window{{1a u0 {front}/.MainActivity}}"
                if command.startswith("dumpsys activity"):
                    return output
                if command.startswith("input "):
                    sent.append(command)
                return ""

            d.device.shell = shell
            with self.assertRaisesRegex(CtlError, why):
                d.screen()
            with self.assertRaisesRegex(CtlError, f"Timed out.*{why}"):
                d.wait(fragment="HomeFragment", gone=True, timeout=0)
            front = "com.other.app"
            shown = d.screen("com.example.app")  # not in front: said, not raised
            self.assertEqual((shown["foreground"], shown["resumed"]), (False, []))
            self.assertIn(why, shown["dumpFailed"])
            with self.assertRaisesRegex(CtlError, f"Cannot check a guard.*{why}"):
                d.click("ok")
            self.assertEqual(sent, [])

    def test_a_failed_dump_of_an_activity_behind_does_not_matter(self):
        d, _ = make_driver(self)
        behind = "  ACTIVITY com.example.app/.Other def456 pid=42\n    Failure while dumping the activity: x\n"

        def shell(command, **options):
            if "mCurrentFocus" in command:
                return "  mCurrentFocus=Window{1a u0 com.example.app/.MainActivity}"
            return DUMPSYS + behind if command.startswith("dumpsys activity") else ""

        d.device.shell = shell
        shown = d.screen()
        self.assertEqual(shown["screen"], ["ListFragment"])
        self.assertNotIn("dumpFailed", shown)

    def test_wait_for_times_out_with_exit_code_124(self):
        d, _ = make_driver(self)
        with self.assertRaises(CtlError) as caught:
            d.wait_for(lambda: False, timeout=0, what="x")
        self.assertEqual(caught.exception.exit_code, 124)

    def test_wait_text_and_gone(self):
        d, _ = make_driver(self)
        self.assertTrue(d.wait(text=["row"], timeout=0)["found"])
        self.assertTrue(d.wait(text="row", timeout=0)["found"], "one string is one text")
        self.assertTrue(d.wait(id=["missing"], gone=True, timeout=0)["gone"])
        for criteria in ({"text": ["row", "absent"]}, {"text": ["row"], "gone": True}):
            with self.assertRaisesRegex(CtlError, "Timed out"):
                d.wait(timeout=0, **criteria)


DUMPSYS = """TASK 1:com.example.app id=1
  ACTIVITY com.example.app/.MainActivity abc123 pid=42
    Local Activity 1 State:
      mResumed=true mStopped=false mFinished=false
      Active Fragments:
        #0: ReportFragment{9d4af3 #0 androidx.lifecycle.report_fragment_tag}
          mFragmentId=#0 mContainerId=#0 mTag=x
          mState=5 mIndex=0
    Local FragmentActivity 1 State:
      mCreated=true mResumed=true mStopped=false    Active Fragments:
    NavHostFragment{4913086} (a1bb72c8-bf7d id=0x7f0a0239)
        mFragmentId=#7f0a0239 mContainerId=#7f0a0239 mTag=null
        mState=7 mWho=a
          HomeFragment{5a8766b} (81bd06a3 id=0x7f0a0239 tag=t)
              mFragmentId=#7f0a0239 mContainerId=#7f0a0239
              mState=7 mWho=b
              mParentFragment=NavHostFragment{4913086} (a1bb72c8)
                ListFragment{9620c2} (879b1825 id=0x7f0a01c8)
                    mFragmentId=#7f0a01c8 mContainerId=#7f0a01c8
                    mState=7 mWho=c
          OldFragment{bb5840a} (1c14c443 id=0x7f0a0239)
              mFragmentId=#7f0a0239 mContainerId=#7f0a0239
              mState=1 mWho=d
    Added Fragments:
      #0: NavHostFragment{4913086} (a1bb72c8)
"""


class Placeholders(unittest.TestCase):
    XML = (
        '<hierarchy>'
        '<node resource-id="a:id/name" class="android.widget.EditText" package="a" text="Your name" bounds="[0,0][10,10]" />'
        '<node resource-id="a:id/typed" class="android.widget.EditText" package="a" text="Your name" bounds="[0,10][10,20]" />'
        '<node resource-id="a:id/pin" class="android.widget.EditText" package="a" text="PIN" password="true" '
        'bounds="[0,20][10,30]" />'
        '</hierarchy>'
    )
    HINTS = [
        ["a", "android.widget.EditText", "a:id/name", "[0,0][10,10]"],
        ["a", "android.widget.EditText", "a:id/pin", "[0,20][10,30]"],
    ]

    def test_an_empty_field_has_no_text_only_a_hint(self):
        ui = Snapshot.from_xml(self.XML, self.HINTS)
        empty, typed, pin = ui.elements
        self.assertEqual((empty.text, empty.hint, empty.raw_length), ("", "Your name", 0))
        self.assertEqual((typed.text, typed.hint), ("Your name", ""), "the same words, typed in")
        self.assertEqual((pin.text, pin.hint), ("", "PIN"), "an empty password field holds nothing to redact")
        self.assertEqual(ui.texts(), ["Your name"])
        printed = describe_element(empty)
        self.assertNotIn("text", printed)
        self.assertEqual(printed["hint"], "Your name")

    def test_a_hint_still_finds_its_field(self):
        ui = Snapshot.from_xml(self.XML, self.HINTS)
        for target in ("PIN", "pin", "text:PIN"):
            self.assertEqual([e.id for e in ui.matches(target)], ["pin"], target)
        self.assertEqual(len(ui.matches("Your name")), 2)
        self.assertTrue(ui.contains_text("pin"))
        self.assertTrue(guard_matches({"text": "pin"}, ui.find("pin")))
        self.assertFalse(guard_matches({"text": "pin"}, ui.find("typed")))

    def test_a_ref_goes_stale_when_only_the_hint_differs(self):
        one = Snapshot.from_xml(self.XML, self.HINTS).elements[0]
        other = Snapshot.from_xml(self.XML.replace('text="Your name"', 'text="Other"', 1), self.HINTS).elements[0]
        self.assertNotEqual(signature(one), signature(other))

    def test_snapshot_text_and_the_driver_use_the_helpers_hints(self):
        d, _ = make_driver(self)
        d.device.xml = self.XML
        d.helper.dump = lambda **options: {"xml": self.XML, "hints": self.HINTS, "id": "1", "seq": 1}
        self.assertEqual(d.ui().find("name").hint, "Your name")


class Parsers(unittest.TestCase):
    def test_fragments(self):
        [activity] = parse_activities(DUMPSYS)
        self.assertEqual(activity["activity"], "com.example.app.MainActivity")
        self.assertTrue(activity["resumed"])
        self.assertEqual(
            [(f["name"], f["depth"], f["state"]) for f in activity["fragments"]],
            [("NavHostFragment", 0, 7), ("HomeFragment", 1, 7), ("ListFragment", 2, 7), ("OldFragment", 1, 1)],
        )
        self.assertEqual(summarize(activity), {"resumed": ["HomeFragment", "ListFragment"], "screen": ["ListFragment"]})

    def test_never_guess_between_several_devices(self):
        listed = parse_devices("List of devices attached\nABC123 device usb:1 model:SM_A136W\nemulator-5554 device model:sdk\n\n")
        with self.assertRaisesRegex(CtlError, "Several devices"):
            choose_device(listed)
        self.assertEqual(choose_device(listed, "abc")["serial"], "ABC123")
        self.assertEqual(choose_device(listed, "sm_a1")["serial"], "ABC123")
        self.assertEqual(choose_device(listed[1:])["serial"], "emulator-5554")
        with self.assertRaisesRegex(CtlError, "No device matches"):
            choose_device(listed, "zzz")
        with self.assertRaisesRegex(CtlError, "Accept the USB debugging prompt"):
            choose_device(parse_devices("X unauthorized usb:1"))

    def test_a_nickname_means_one_device_connected_or_not(self):
        listed = parse_devices("List of devices attached\nABC123 device model:SM_A136W\nXYZ789 device model:sdk\n")
        names = {"sm": "XYZ789", "away": "GONE1"}
        # Before the model that starts the same way.
        self.assertEqual(choose_device(listed, "sm", names)["serial"], "XYZ789")
        self.assertEqual(choose_device(listed, "abc", names)["serial"], "ABC123")
        with self.assertRaisesRegex(CtlError, r"'away' \(GONE1\) is not connected"):
            choose_device(listed[:1], "away", names)

    def test_the_devices_file(self):
        directory = Path(temp(self, "config"))
        devices = Devices(directory)
        self.assertEqual(devices.load(), {})
        for text, why in (
            ("[]", "must hold an object"),
            ('{"a": {"port": 1}}', "needs \"serial\""),
            ('{"a": {"serial": "X", "port": "8767"}}', "must be a number"),
            ('{"a": {"serial": "X"}, "b": {"serial": "X"}}', "same serial"),
            ('{"a": {"serial": "X", "port": 9}, "b": {"serial": "Y", "port": 9}}', "same port"),
            ('{"a": {"serial": "X"}, "X": {"serial": "Y"}}', "is the serial of"),
            ("{", "Cannot read"),
        ):
            devices.file.write_text(text)
            with self.assertRaisesRegex(CtlError, why):
                devices.load()

    def test_the_ports_an_earlier_version_kept_are_taken_over(self):
        directory = Path(temp(self, "config"))
        old = directory / "helper-ports.json"
        old.write_text('{"R1": 8767, "R2": 8768}')
        devices = Devices(directory)
        self.assertEqual(devices.load(), {"R1": {"serial": "R1", "port": 8767}, "R2": {"serial": "R2", "port": 8768}})
        self.assertFalse(old.exists())
        self.assertTrue(directory.joinpath("helper-ports.json.old").exists())

    def test_typing_keys_quoting(self):
        self.assertEqual(input_text_chunks("hi there"), ["hi%sthere"])
        self.assertEqual(input_text_chunks("a%sb"), ["a%", "sb"])
        with self.assertRaisesRegex(CtlError, "ASCII"):
            input_text_chunks("café")
        self.assertEqual(key_code("back"), "KEYCODE_BACK")
        with self.assertRaisesRegex(CtlError, "Unknown key"):
            key_code("back; reboot")
        self.assertEqual(quote("it's $x"), """'it'\\''s $x'""")

    def test_nothing_unchecked_reaches_the_devices_shell(self):
        # A trailing newline would end the command and start another.
        for bad in ("com.example.app\n", "com.exämple.app", "com.example.app;reboot"):
            with self.assertRaisesRegex(CtlError, "Not a package name"):
                check_package(bad)
        with self.assertRaisesRegex(CtlError, "Unknown key"):
            key_code("4\n")
        self.assertEqual(quote("a\n"), "'a\n'")
        d, _ = make_driver(self)
        with self.assertRaisesRegex(CtlError, "Bad directory"):
            d.list_files("com.example.app", "x\n")
        with self.assertRaisesRegex(CtlError, "Bad preferences file"):
            d.prefs("com.example.app", "x\n", ["k"])
        with self.assertRaisesRegex(CtlError, "keys to read"):
            d.prefs("com.example.app", "x", ["k\n"])
        with self.assertRaisesRegex(CtlError, "--since"):
            d.logs(since="11-29 14:03:12.000\n")

    def test_keyboard_detected_and_closed_before_a_tap_that_it_covers(self):
        keyboard = (
            "  mInputShown=true\n  InsetsSource type=ITYPE_IME frame=[0,320][720,1600] visibleFrame=[0,320][720,1600] visible=true"
        )
        self.assertEqual(parse_keyboard(keyboard), {"shown": True, "top": 320})
        self.assertEqual(parse_keyboard("  mInputShown=false"), {"shown": False, "top": None})
        d, sent = make_driver(self)
        up = True

        def shell(command, **options):
            nonlocal up
            if command.startswith("dumpsys input_method"):
                return keyboard if up else "mInputShown=false"
            if "KEYCODE_BACK" in command:
                up = False
            if command.startswith("input "):
                sent.append(command)
            return ""

        d.device.shell = shell
        d.click("ok")  # at y=350, under the keyboard
        self.assertEqual(sent, ["input keyevent KEYCODE_BACK", "tap 180 350"])
        self.assertEqual(d.hide_keyboard(), {"hidden": False})

    def test_preferences_xml(self):
        self.assertEqual(
            parse_prefs('<boolean name="on" value="true" />\n<int name="n" value="3" />\n<string name="s">a &amp; b</string>'),
            {"on": True, "n": 3, "s": "a & b"},
        )
        # As grep gives them: indented, and only the first line of a longer value.
        self.assertEqual(
            parse_prefs('    <long name="t" value="9" />\n    <string name="long">first\n    <float name="f" value="1.5" />\n'),
            {"t": 9, "f": 1.5},
        )

    def test_options(self):
        options, rest = parse_global(["-d", "x", "plugin.a", "m", "--flag", "--yes", "--", "--yes"])
        self.assertEqual((options["device"], options["yes"], rest), ("x", True, ["plugin.a", "m", "--flag", "--yes"]))
        self.assertEqual(
            parse_options(["--tag", "A", "--tag", "B", "x"], {"--tag": "list"}, "logs"), ({"tag": ["A", "B"]}, ["x"])
        )
        with self.assertRaisesRegex(CtlError, "unknown option"):
            parse_options(["--nope"], {}, "logs")

    def test_programs_here(self):
        self.assertEqual(run("printf", ["a\\r\\n"]), "a\r\n", "line endings are left alone")
        self.assertEqual(run("cat", []), "", "no input is taken from the caller")
        with self.assertRaisesRegex(CtlError, "adb not found"):
            run("/no/such/adb", [])
        with self.assertRaisesRegex(CtlError, "thing failed: oops"):
            run("sh", ["-c", "echo oops >&2; exit 3"], name="thing")
        with self.assertRaisesRegex(CtlError, "timed out"):
            run("sleep", ["5"], timeout=0.1)


class GalleryPhone(FakeDevice):
    """Keeps what is pushed to it and every shell command; its clock is fixed."""

    def __init__(self, listed="Row: 0 is_pending=0", folder=False):
        super().__init__()
        self.listed = listed
        self.folder = folder  # whether a path asked about is one
        self.commands = []
        self.pushed = []

    def adb(self, args, **options):
        _, local, remote = args
        self.pushed.append((remote, Path(local).read_bytes(), int(os.stat(local).st_mtime)))
        return ""

    def shell(self, command, **options):
        self.commands.append(command)
        if command == "date +%s":
            return "1000000\n"
        if command.startswith("date -r "):
            return "2026-11-29T19:25:44\n"
        if command.startswith("[ -d "):
            return "yes\n" if self.folder else ""
        return self.listed if command.startswith("content query") else ""


class Pictures(unittest.TestCase):
    def phone(self, **options):
        device = GalleryPhone(**options)
        driver = Driver(device, FakeHelper(device), cache_dir=temp(self, "cache"))
        return AppSession(driver, "com.example.my_app"), device

    def picture(self, name="a.png"):
        file = Path(temp(self, "picture")) / name
        file.write_bytes(b"picture")
        os.utime(file, (5, 5))
        return file

    def test_a_plugins_picture_goes_to_its_apps_folder_dated_by_the_phone(self):
        asc, device = self.phone()
        file = self.picture()
        added = asc.add_picture(file, ahead=60)
        path = "/storage/emulated/0/Pictures/android-session-ctl/com.example.my_app/a.png"
        self.assertEqual(added["path"], path)
        self.assertEqual(added["date"].isoformat(), "2026-11-29T19:25:44")
        self.assertEqual(device.pushed, [(path, b"picture", 1000060)])
        self.assertEqual(int(file.stat().st_mtime), 5, "the caller's file keeps its date")
        self.assertIn(f"content call --uri content://media --method scan_file --arg {path}", device.commands)

    def test_any_path_inside_the_pictures_folder_whatever_the_file_is_called(self):
        asc, device = self.phone()
        for subpath in ("b.png", "one/two/b.png"):
            path = f"/storage/emulated/0/Pictures/android-session-ctl/{subpath}"
            self.assertEqual(asc.driver.add_picture(self.picture("my photo.png"), subpath)["path"], path)
            self.assertEqual(device.pushed[-1][0], path)
        self.assertIn("mkdir -p /storage/emulated/0/Pictures/android-session-ctl/one/two", device.commands)

    def test_the_helper_is_there_before_the_picture(self):
        asc, device = self.phone()
        before = []
        asc.driver.helper.require = lambda: before.append(len(device.commands) + len(device.pushed))
        asc.add_picture(self.picture())
        self.assertEqual(before, [0], "a helper started later would remove the picture")

    def test_the_helper_removes_the_folders_pictures_and_files_are_added_to(self):
        source = SOURCE.read_text(encoding="utf-8")
        self.assertIn(f'String PICTURES = "{_PICTURES}";', source)
        self.assertIn(f'String FILES = "{_FILES}";', source)
        self.assertIn("new String[] {PICTURES, FILES}", source)

    def test_refusals(self):
        asc, device = self.phone()
        bad = ("", "a b.png", "it's.png", ".hidden.png", "..", "../x.png", "a/../x.png", "/x.png", "a//x.png", "a/")
        for subpath in bad:
            with self.assertRaisesRegex(CtlError, "Bad picture path"):
                asc.driver.add_picture(self.picture(), subpath)
            with self.assertRaisesRegex(CtlError, "Bad picture path"):
                asc.driver.remove_pictures(subpath)
        with self.assertRaisesRegex(CtlError, "Bad picture path"):
            asc.add_picture(self.picture("my photo.png"))
        with self.assertRaisesRegex(CtlError, "No such file"):
            asc.add_picture("/nowhere/a.png")
        self.assertEqual(device.commands + device.pushed, [], "nothing reached the phone")
        asc, _ = self.phone(listed="No result found.")
        with self.assertRaisesRegex(CtlError, "does not list it"):
            asc.add_picture(self.picture())
        asc, device = self.phone(folder=True)
        with self.assertRaisesRegex(CtlError, "is a folder"):
            asc.driver.add_picture(self.picture(), "a")
        self.assertEqual(device.pushed, [])

    def test_removal_is_of_that_path_only(self):
        asc, device = self.phone()
        asc.remove_pictures()
        deleted, cleared = device.commands
        folder = "/storage/emulated/0/Pictures/android-session-ctl"
        app = f"{folder}/com.example.my_app"
        # The whole path, not a pattern: "_" in an application id must not match other folders.
        self.assertEqual(
            shlex.split(deleted)[-1], f"_data='{app}' OR substr(_data,1,{len(app) + 1})='{app}/'"
        )
        self.assertEqual(cleared, f"rm -rf {app}; rmdir {folder} 2>/dev/null || true")

        device.commands.clear()
        asc.driver.remove_pictures("one/two/b.png")
        self.assertEqual(
            device.commands[-1],
            f"rm -rf {folder}/one/two/b.png; rmdir {folder}/one/two {folder}/one {folder} 2>/dev/null || true",
        )


class Files(unittest.TestCase):
    FOLDER = "/storage/emulated/0/Documents/android-session-ctl"

    def phone(self, **options):
        device = GalleryPhone(**options)
        driver = Driver(device, FakeHelper(device), cache_dir=temp(self, "cache"))
        return AppSession(driver, "com.example.my_app"), device

    def document(self, name="a.pdf"):
        file = Path(temp(self, "file")) / name
        file.write_bytes(b"%PDF")
        os.utime(file, (5, 5))
        return file

    def test_a_plugins_file_goes_to_its_apps_folder_dated_now_by_the_phone(self):
        asc, device = self.phone()
        file = self.document()
        path = f"{self.FOLDER}/com.example.my_app/a-0badcafe.pdf"
        with mock.patch("android_session_ctl.driver.os.urandom", return_value=bytes.fromhex("0badcafe")):
            self.assertEqual(asc.add_file(file), {"path": path, "name": "a-0badcafe.pdf"})
        self.assertEqual(device.pushed, [(path, b"%PDF", 1000000)], "recent, so that the picker lists it first")
        self.assertEqual(int(file.stat().st_mtime), 5, "the caller's file keeps its date")
        self.assertIn(f"content call --uri content://media --method scan_file --arg {path}", device.commands)
        query = next(c for c in device.commands if c.startswith("content query"))
        self.assertIn("content://media/external/file ", query)

    def test_any_path_inside_the_files_folder(self):
        asc, device = self.phone()
        added = asc.driver.add_file(self.document("my report.pdf"), "one/b.pdf")
        self.assertRegex(added["name"], r"^b-[0-9a-f]{8}\.pdf$")
        self.assertEqual(added["path"], f"{self.FOLDER}/one/{added['name']}")
        self.assertIn(f"mkdir -p {self.FOLDER}/one", device.commands)

    def test_every_added_file_gets_a_name_of_its_own(self):
        asc, _ = self.phone()
        for given, shape in (("a.pdf", r"a-\w{8}\.pdf"), ("a.tar.gz", r"a\.tar-\w{8}\.gz"), ("notes", r"notes-\w{8}")):
            first, second = (asc.driver.add_file(self.document(), given)["name"] for _ in range(2))
            self.assertRegex(first, f"^{shape}$")
            self.assertNotEqual(first, second)

    def test_the_helper_is_there_before_the_file(self):
        asc, device = self.phone()
        before = []
        asc.driver.helper.require = lambda: before.append(len(device.commands) + len(device.pushed))
        asc.add_file(self.document())
        self.assertEqual(before, [0], "a helper started later would remove the file")

    def test_refusals(self):
        asc, device = self.phone()
        for subpath in ("", "a b.pdf", ".hidden", "../x.pdf", "/x.pdf", "a/"):
            with self.assertRaisesRegex(CtlError, "Bad file path"):
                asc.driver.add_file(self.document(), subpath)
            with self.assertRaisesRegex(CtlError, "Bad file path"):
                asc.driver.remove_files(subpath)
        with self.assertRaisesRegex(CtlError, "No such file"):
            asc.add_file("/nowhere/a.pdf")
        self.assertEqual(device.commands + device.pushed, [], "nothing reached the phone")
        asc, _ = self.phone(listed="No result found.")
        with self.assertRaisesRegex(CtlError, "does not list it"):
            asc.add_file(self.document())

    def test_removal_is_of_that_path_only(self):
        asc, device = self.phone()
        asc.remove_files()
        deleted, cleared = device.commands
        app = f"{self.FOLDER}/com.example.my_app"
        self.assertEqual(shlex.split(deleted)[-1], f"_data='{app}' OR substr(_data,1,{len(app) + 1})='{app}/'")
        self.assertEqual(cleared, f"rm -rf {app}; rmdir {self.FOLDER} 2>/dev/null || true")


class FilePickerPhone:
    """The app com.example.app has opened the file picker. Searching its recent files shows these names."""

    PICKER = "com.google.android.documentsui"

    def __init__(self, case, names, added=("a.pdf",)):
        self.driver, self.sent = make_driver(case)
        self.added = added  # the files in the app's folder
        self.front = self.PICKER
        self.searches = []

        def element(number, **attributes):
            return node(package=self.PICKER, clickable="true", bounds=f"[0,{number}00][100,{number}50]", **attributes)

        def screen(*elements):
            return f"<hierarchy>{''.join(elements)}</hierarchy>"

        def titled(number, text):
            return element(number, text=text, **{"resource-id": f"{self.PICKER}:id/title"})

        search = element(2, **{"resource-id": f"{self.PICKER}:id/option_menu_search"})
        field = {"resource-id": f"{self.PICKER}:id/search_src_text", "class": "android.widget.AutoCompleteTextView"}
        results = [titled(5 + n, name) for n, name in enumerate(names)]
        # Each tap leads to the next screen; typing the name leads to the results.
        self.screens = [
            screen(element(0, **{"content-desc": "Show roots"})),
            screen(titled(1, "Recent")),
            screen(search),
            screen(element(3, focused="true", **field)),
        ]
        self.results = screen(element(3, focused="true", text="a.pdf", **field), *results)
        self.driver.device.xml = self.screens.pop(0)
        self.driver.device.shell = self.shell
        self.driver.helper.tap = self.tap
        self.driver.helper.set_text = self.set_text

    def shell(self, command, **options):
        if "mCurrentFocus" in command:
            return f"  mCurrentFocus=Window{{1a u0 {self.front}/.Main}}"
        if command.startswith("[ -f "):
            folder = "/storage/emulated/0/Documents/android-session-ctl/com.example.app"
            return "yes\n" if command.split()[2] in [f"{folder}/{name}" for name in self.added] else ""
        if command.startswith("input "):
            self.sent.append(command)
        return ""

    def tap(self, dump, point):
        self.sent.append(f"tap {point[1] // 100}")
        if point[1] >= 500:
            self.front = "com.example.app"
        elif self.screens:
            self.driver.device.xml = self.screens.pop(0)
        return True

    def set_text(self, request):
        self.searches.append(request["text"])
        self.driver.device.xml = self.results
        return {"ok": True}


class PickingFiles(unittest.TestCase):
    def test_the_file_is_searched_for_among_the_recent_ones_and_tapped(self):
        phone = FilePickerPhone(self, ["a.pdf.txt", "a.pdf"])
        asc = AppSession(phone.driver, "com.example.app")
        picked = "/storage/emulated/0/Documents/android-session-ctl/com.example.app/a.pdf"
        self.assertEqual(asc.pick_file("a.pdf"), {"picked": picked})
        self.assertEqual(phone.searches, ["a.pdf"])
        # Show roots, Recent, Search, the field, then the file of exactly that name.
        self.assertEqual(phone.sent, ["tap 0", "tap 1", "tap 2", "tap 3", "tap 6"])

    def test_nothing_is_picked_unless_exactly_one_file_has_the_name(self):
        for names, error in ((["a.pdf", "a.pdf"], "Several files"), (["b.pdf"], "Timed out")):
            phone = FilePickerPhone(self, names)
            with mock.patch("android_session_ctl.driver.time.sleep"):
                with self.assertRaisesRegex(CtlError, error):
                    AppSession(phone.driver, "com.example.app").pick_file("a.pdf", timeout=0.1)
            self.assertEqual(phone.sent[4:], ["input keyevent KEYCODE_BACK"] * 4, "backed out of the picker")

    def test_a_name_that_is_not_in_the_apps_folder_is_not_searched_for(self):
        phone = FilePickerPhone(self, ["a.pdf"], added=())  # elsewhere on the phone only
        with mock.patch("android_session_ctl.driver.time.sleep"):
            with self.assertRaisesRegex(CtlError, "No file .*/com.example.app/a.pdf"):
                AppSession(phone.driver, "com.example.app").pick_file("a.pdf")
        self.assertEqual((phone.searches, set(phone.sent)), ([], {"input keyevent KEYCODE_BACK"}))

    def test_backing_out_stops_once_the_picker_is_gone(self):
        phone = FilePickerPhone(self, [])
        plain = phone.shell

        def shell(command, **options):
            if command == "input keyevent KEYCODE_BACK":
                phone.front = "com.example.app"
            return plain(command, **options)

        phone.driver.device.shell = shell
        with mock.patch("android_session_ctl.driver.time.sleep"):
            with self.assertRaisesRegex(CtlError, "Timed out"):
                AppSession(phone.driver, "com.example.app").pick_file("a.pdf", timeout=0.1)
        self.assertEqual(phone.sent[4:], ["input keyevent KEYCODE_BACK"], "no Back reaches the app")


class PickerPhone:
    """The app com.example.app has opened a photo picker that shows these tiles, each by its label."""

    def __init__(self, case, labels, done=False, owner="com.google.android.photopicker"):
        self.driver, self.sent = make_driver(case)
        self.front = "com.google.android.photopicker"
        self.done = done  # whether the picker waits for its button
        tiles = "".join(
            node(package=owner, **{"content-desc": label}, bounds=f"[{n * 100},0][{n * 100 + 100},100]")
            for n, label in enumerate(labels)
        )
        button = node(package=self.front, text="Done", clickable="true", bounds="[0,500][100,600]")
        self.screens = [f"<hierarchy>{tiles}</hierarchy>", f"<hierarchy>{tiles}{button}</hierarchy>"]
        self.driver.device.xml = self.screens[0]
        self.driver.device.shell = self.shell
        self.driver.helper.tap = self.tap

    def shell(self, command, **options):
        if "mCurrentFocus" in command:
            return f"  mCurrentFocus=Window{{1a u0 {self.front}/.Main}}"
        if command.startswith("input "):
            self.sent.append(command)
        return ""

    def tap(self, dump, point):
        self.sent.append(f"tap {point[0]} {point[1]}")
        if self.done and point[1] < 500:
            self.driver.device.xml = self.screens[1]
        else:
            self.front = "com.example.app"
        return True


class PickingPictures(unittest.TestCase):
    DATE = datetime(2026, 11, 29, 19, 5)
    LABEL = "Photo taken on Nov 29, 2026 7:05 PM"

    def test_the_label_of_a_date(self):
        for hour, shown in ((0, "12:05 AM"), (9, "9:05 AM"), (12, "12:05 PM"), (23, "11:05 PM")):
            self.assertEqual(picker_label(datetime(2026, 3, 3, hour, 5)), f"Photo taken on Mar 3, 2026 {shown}")

    def test_the_picture_of_that_date_is_tapped(self):
        narrow = self.LABEL.replace(" PM", "\u202fPM")
        phone = PickerPhone(self, ["Photo taken on Nov 29, 2026 7:04 PM", narrow])
        asc = AppSession(phone.driver, "com.example.app")
        self.assertEqual(asc.pick_picture(self.DATE), {"picked": self.LABEL})
        self.assertEqual(phone.sent, ["tap 150 50"])

    def test_a_picker_that_waits_for_its_button(self):
        phone = PickerPhone(self, [self.LABEL], done=True)
        phone.driver.pick_picture(self.DATE, "com.example.app")
        self.assertEqual(phone.sent, ["tap 50 50", "tap 50 550"])

    def test_nothing_is_picked_unless_exactly_one_picture_has_the_date(self):
        for labels, error, options in (
            ([self.LABEL, self.LABEL], "Several pictures", {}),
            (["Photo taken on Jan 1, 2026 1:00 AM"], "Timed out", {}),
            ([self.LABEL], "Timed out", {"owner": "com.other.app"}),
        ):
            phone = PickerPhone(self, labels, **options)
            with self.assertRaisesRegex(CtlError, error):
                phone.driver.pick_picture(self.DATE, "com.example.app", timeout=0.1)
            self.assertEqual(phone.sent, ["input keyevent KEYCODE_BACK"], "the picker is closed, with nothing tapped")


class Screencap(unittest.TestCase):
    def test_both_header_lengths(self):
        data = bytes([1, 2, 3, 255, 4, 5, 6, 255])
        for extra in (b"", bytes(4)):  # without and with a color space
            pixels = parse_screencap(struct.pack("<III", 2, 1, 1) + extra + data)
            self.assertEqual((pixels.width, pixels.height), (2, 1))
            self.assertEqual(pixels.rgb(1, 0), (4, 5, 6))
        for point in ((2, 0), (0, 1), (-1, 0)):
            with self.assertRaisesRegex(CtlError, "No pixel"):
                pixels.rgb(*point)

    def test_output_it_cannot_read(self):
        for raw in (b"", b"short", struct.pack("<III", 2, 1, 1) + bytes(3), struct.pack("<III", 2, 1, 4) + bytes(8)):
            with self.assertRaisesRegex(CtlError, "no pixels"):
                parse_screencap(raw)


class PluginLoading(unittest.TestCase):
    def setUp(self):
        self.dir = temp(self, "plugins")
        self.env = {"ANDROID_SESSION_CTL_CONFIG_DIR": temp(self, "config")}

    def write(self, name, source):
        Path(self.dir, name).write_text(source, encoding="utf-8")

    def test_found_on_the_path_public_methods_only_guards_fail_closed(self):
        self.write(
            "demo.py",
            """
class Plugin:
    package = "com.example.app"
    guards = [{"id": "ok", "reason": "no"}]
    def __init__(self, asc): self.asc = asc
    def help(self): return "help"
    def say_hello(self, name): return self.asc.package + " " + name
    def _private(self): return 1
    @property
    def shown(self): return 1
""",
        )
        self.write("_shared.py", "raise RuntimeError('not a plugin')")
        add_plugin_dir(self.dir, self.env)
        plugins = Plugins(env=self.env)
        self.assertEqual([p["namespace"] for p in plugins.found()], ["demo"])
        self.assertEqual(plugins.invoke("demo", [], None), "help")
        self.assertEqual(plugins.invoke("demo", ["say-hello", "you"], None), "com.example.app you")
        for bad in ("_private", "__init__", "--init--", "to-string", "asc", "package", "shown", "missing"):
            with self.assertRaisesRegex(CtlError, "no method"):
                plugins.invoke("demo", [bad], None)
        for args in (["say-hello"], ["say-hello", "a", "b"]):
            with self.assertRaisesRegex(CtlError, "plugin.demo say-hello: .*argument"):
                plugins.invoke("demo", args, None)
        with self.assertRaisesRegex(CtlError, "No plugin 'other'"):
            plugins.load("other")
        self.assertEqual(len(plugins.guards_for("com.example.app")), 1)
        self.assertEqual(plugins.guards_for("com.other.app"), [])
        self.assertFalse(Path(self.dir, "__pycache__").exists(), "nothing is left in the app's repository")

        self.write("broken.py", "class Plugin(")
        with self.assertRaisesRegex(CtlError, "Cannot read safety guards"):
            Plugins(env=self.env).guards_for("com.example.app")

    def test_another_build_of_the_app_and_guards_follow_it(self):
        self.write(
            "demo.py",
            r"""
class Plugin:
    package = "com.example.app"
    variants = r"^com\.example\.app(\.\w+)*$"
    guards = [{"id": "ok"}]
    def __init__(self, asc): self.asc = asc
    def help(self): pass
    def which(self): return self.asc.package
""",
        )
        add_plugin_dir(self.dir, self.env)

        def guarded(plugins, package):
            return len(plugins.guards_for(package)) == 1

        usual = Plugins(env=self.env)
        self.assertEqual(usual.invoke("demo", ["which"], None), "com.example.app")
        self.assertTrue(guarded(usual, "com.example.app.debug"), "a recognised variant, not selected")
        self.assertFalse(guarded(usual, "org.me.build"))

        once = Plugins(env=self.env, app="org.me.build")
        self.assertEqual(once.invoke("demo", ["which"], None), "org.me.build")
        self.assertTrue(guarded(once, "org.me.build"))

        set_plugin_package("demo", "org.me.saved", self.env)
        saved = Plugins(env=self.env)
        self.assertTrue(guarded(saved, "org.me.saved"), "a core click is covered too")
        self.assertEqual(saved.invoke("demo", ["which"], None), "org.me.saved")
        self.assertEqual(Plugins(env=self.env, app="org.me.build").invoke("demo", ["which"], None), "org.me.build")

        set_plugin_package("demo", None, self.env)
        self.assertEqual(Plugins(env=self.env).package_for("demo")["from"], "default")
        with self.assertRaisesRegex(CtlError, "Not a package name"):
            set_plugin_package("demo", "not a package", self.env)
        with self.assertRaisesRegex(CtlError, "Not a package name"):
            Plugins(env=self.env, app="x; reboot")


class Registration(unittest.TestCase):
    def setUp(self):
        self.config = temp(self, "config")
        self.listed = [{"serial": "R1", "state": "device", "model": "M", "product": None}]
        forwards = []

        def adb(device, args, **options):
            if args[1] == "--list":
                return "\n".join(forwards)
            if args[1] == "--no-rebind":
                forwards.append(f"{device.serial} {args[2]} {args[3]}")
            if args[1] == "--remove":
                forwards[:] = [f for f in forwards if f" {args[2]} " not in f]
            return ""

        for patched in (
            mock.patch.dict(os.environ, {"ANDROID_SESSION_CTL_CONFIG_DIR": self.config, "ANDROID_SESSION_CTL_DEVICE": ""}),
            mock.patch("android_session_ctl.cli.list_devices", lambda: self.listed),
            mock.patch("android_session_ctl.adb.list_devices", lambda adb: self.listed),
            mock.patch("android_session_ctl.adb.Device.adb", adb),
        ):
            patched.start()
            self.addCleanup(patched.stop)

    def command(self, *args):
        output = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with contextlib.redirect_stdout(output):
            code = main(list(args))
        output.seek(0)
        return code, json.loads(output.read())

    def test_a_device_cannot_be_used_until_it_is_registered(self):
        for args in (["status"], ["helper", "install"], ["record", "status"], ["press", "wake"]):
            code, answer = self.command(*args)
            self.assertEqual(code, 1)
            self.assertIn("R1 is not registered. Run `android-session-ctl register-device <nickname> R1`", answer["error"])
        self.assertEqual(Devices(self.config).load(), {})
        self.assertIsNone(self.command("devices")[1][0]["nickname"])

        code, answer = self.command("register-device", "mine")
        self.assertEqual(answer, {"registered": "mine", "serial": "R1", "port": 8767, "connected": True})
        self.assertEqual(self.command("devices")[1][0]["nickname"], "mine")
        self.assertEqual(self.command("-d", "mine", "record", "status"), (0, {"recording": False}))

    def test_registering_again_renames_or_changes_the_port(self):
        self.command("register-device", "mine")
        answer = self.command("register-device", "desk", "R1", "--port", "9000")[1]
        self.assertEqual((answer["renamedFrom"], answer["port"]), ("mine", 9000))
        self.assertEqual(Devices(self.config).load(), {"desk": {"serial": "R1", "port": 9000}})

        away = self.command("register-device", "away", "R2")[1]
        self.assertEqual(away, {"registered": "away", "serial": "R2", "connected": False})
        for args, why in (
            (["desk", "R3"], "already the device R1"),
            (["other", "R3", "--port", "9000"], "kept for the device desk"),
            (["bad name", "R3"], "A nickname is"),
            (["x", "R3", "--port", "80"], "--port takes"),
            ([], "usage"),
        ):
            self.assertIn(why, self.command("register-device", *args)[1]["error"])
        self.assertEqual(list(Devices(self.config).load()), ["desk", "away"])

        self.assertEqual(
            self.command("registered-devices")[1],
            [
                {"nickname": "desk", "serial": "R1", "port": 9000, "connected": True, "state": "device", "model": "M"},
                {"nickname": "away", "serial": "R2", "connected": False},
            ],
        )

        self.listed = []
        self.assertIn("only when one device is connected", self.command("register-device", "x")[1]["error"])


class CommandLine(unittest.TestCase):
    def setUp(self):
        patched = mock.patch.dict(os.environ, {"ANDROID_SESSION_CTL_CONFIG_DIR": temp(self, "config"), "ADB": "/no/such/adb"})
        patched.start()
        self.addCleanup(patched.stop)

    def command(self, *args):
        output = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with contextlib.redirect_stdout(output):
            code = main(list(args))
        output.seek(0)
        return code, output.read()

    def test_output_and_exit_status(self):
        self.assertEqual(self.command()[0], 1)
        self.assertEqual(self.command("help")[0], 0)
        code, output = self.command("status")
        self.assertEqual(code, 1)
        self.assertIn("adb not found", json.loads(output)["error"])
        code, output = self.command("--app", "a.b", "status")
        self.assertIn("--app applies to plugin commands", json.loads(output)["error"])

    def test_picture_commands_say_how_they_are_used(self):
        for args in (["add-picture"], ["add-picture", "a.b"], ["add-picture", "a.b", "x.png", "y.png"]):
            self.assertIn("usage: add-picture", json.loads(self.command(*args)[1])["error"])
        for args in (["remove-pictures"], ["remove-pictures", "a.b", "c.d"]):  # one path at a time
            self.assertIn("usage: remove-pictures", json.loads(self.command(*args)[1])["error"])
        error = json.loads(self.command("add-picture", "a.b", "x.png", "--ahead", "soon")[1])["error"]
        self.assertIn("--ahead takes a non-negative number", error)

    def test_picture_commands_reach_the_driver(self):
        added = {"path": "/p/x.png", "date": datetime(2026, 11, 29, 19, 25, 44)}
        with (
            mock.patch("android_session_ctl.cli.connect"),
            mock.patch("android_session_ctl.cli.Devices"),
            mock.patch("android_session_ctl.cli.Helper"),
            mock.patch("android_session_ctl.cli.Journal.watch"),
            mock.patch.object(Driver, "add_picture", return_value=added) as add,
            mock.patch.object(Driver, "remove_pictures", return_value={"removed": "/p"}) as remove,
        ):
            code, output = self.command("add-picture", "x.png", "a/b.png", "--ahead", "60")
            self.assertEqual((code, json.loads(output)), (0, {"path": "/p/x.png", "date": "2026-11-29T19:25:44"}))
            add.assert_called_once_with("x.png", "a/b.png", ahead=60)
            self.assertEqual(self.command("remove-pictures", "a.b")[0], 0)
            remove.assert_called_once_with("a.b")

    def test_file_commands_say_how_they_are_used(self):
        for args in (["add-file"], ["add-file", "a.pdf"], ["add-file", "a.pdf", "x.pdf", "y.pdf"]):
            self.assertIn("usage: add-file", json.loads(self.command(*args)[1])["error"])
        for args in (["remove-files"], ["remove-files", "a.b", "c.d"]):
            self.assertIn("usage: remove-files", json.loads(self.command(*args)[1])["error"])

    def test_file_commands_reach_the_driver(self):
        with (
            mock.patch("android_session_ctl.cli.connect"),
            mock.patch("android_session_ctl.cli.Devices"),
            mock.patch("android_session_ctl.cli.Helper"),
            mock.patch("android_session_ctl.cli.Journal.watch"),
            mock.patch.object(Driver, "add_file", return_value={"path": "/p/x.pdf", "name": "x.pdf"}) as add,
            mock.patch.object(Driver, "remove_files", return_value={"removed": "/p"}) as remove,
        ):
            self.assertEqual(self.command("add-file", "x.pdf", "a/b.pdf")[0], 0)
            add.assert_called_once_with("x.pdf", "a/b.pdf")
            self.assertEqual(self.command("remove-files", "a.b")[0], 0)
            remove.assert_called_once_with("a.b")

    def test_the_sample_plugin_gives_help_without_a_phone(self):
        code, output = self.command("--plugin-dir", str(SAMPLE), "plugin.sample")
        self.assertEqual((code, json.loads(output)["namespace"]), (0, "sample"))
        code, output = self.command("--plugin-dir", str(SAMPLE), "plugin-list")
        self.assertEqual([p["namespace"] for p in json.loads(output)["plugins"]], ["sample"])


class SamplePlugin(unittest.TestCase):
    def test_it_tells_the_screen_by_what_is_visible(self):
        d, _ = make_driver(self)
        asked = []
        d.device.shell = lambda command, **o: asked.append(command) or ""
        plugin = Plugins(flag_dirs=[str(SAMPLE)]).load("sample")(AppSession(d, "com.example.sessionctl"))

        def showing(element_id, package="com.example.sessionctl"):
            d.device.xml = (
                f'<hierarchy><node resource-id="{package}:id/{element_id}" class="android.view.View" '
                f'package="{package}" bounds="[0,0][10,10]" /></hierarchy>'
            )
            return plugin._where()

        for element_id, screen in (
            ("name_input", "home"),
            ("settings_button", "home"),
            ("greet_count_text", "settings"),
            ("erase_button", "settings"),
            ("something_else", "unknown"),
        ):
            self.assertEqual(showing(element_id), screen, element_id)
        self.assertIsNone(showing("name_input", package="com.other.app"), "another app's field of the same name")
        self.assertEqual([c for c in asked if "dumpsys activity" in c], [])


# A phone whose focused window is `front`; the UI dump is always com.example.app's.
def phone(case, front, focused_app=None, keyboard=False):
    d, sent = make_driver(case)

    def shell(command, **options):
        if "mCurrentFocus" in command:
            return f"  mCurrentFocus=Window{{1a u0 {front}}}"
        if "mFocusedApp" in command:
            return f"  mFocusedApp=ActivityRecord{{2b u0 {focused_app}/.Main}} t1}}"
        if command.startswith("dumpsys input_method"):
            return "mInputShown=true" if keyboard else "mInputShown=false"
        if command.startswith("input "):
            sent.append(command)
        return ""

    d.device.shell = shell
    return d, sent


class OwnApp(unittest.TestCase):
    def test_a_plugin_acts_only_on_its_own_app(self):
        d, sent = phone(self, "com.other.app/.Main", keyboard=True)
        mine = AppSession(d, "com.example.mine")  # the dump shows com.example.app
        for action in (
            lambda: mine.click("ok"),
            lambda: mine.click("no such id"),
            lambda: mine.type("pin", "1"),
            lambda: mine.type(None, "1"),
            lambda: mine.press("back"),
            lambda: mine.scroll("down"),
            lambda: mine.hide_keyboard(),
        ):
            with self.assertRaisesRegex(CtlError, r"Refused: .* not com\.example\.mine"):
                action()
        self.assertEqual(sent, [], "nothing reached the phone")

        d.press("back")  # the command line is not limited
        self.assertEqual(sent, ["input keyevent KEYCODE_BACK"])

    def test_a_plugins_own_app_and_apps_a_call_allows(self):
        d, sent = phone(self, "com.example.app/com.example.app.Main")
        app = AppSession(d, "com.example.app")
        app.click("ok")
        app.press("back", "KEYCODE_A")
        app.type(None, "hi")
        app.scroll("down")
        self.assertEqual(len(sent), 4)

        d, sent = phone(self, "com.google.android.permissioncontroller/.Grant")
        asking = AppSession(d, "com.example.app")
        with self.assertRaisesRegex(CtlError, "Refused"):
            asking.press("back")
        asking.press("back", allow=asking.permission_prompts)
        self.assertEqual(sent, ["input keyevent KEYCODE_BACK"])

        AppSession(make_driver(self)[0], "com.example.mine").click("ok", allow="com.example.app")

    def test_pop_up_menus_count_as_their_app_the_notification_shade_does_not(self):
        d, sent = phone(self, "PopupWindow:3c4d", focused_app="com.example.app")
        AppSession(d, "com.example.app").press("back")
        self.assertEqual(len(sent), 1)
        with self.assertRaisesRegex(CtlError, "Refused"):
            AppSession(d, "com.example.mine").press("back")

        d, sent = phone(self, "NotificationShade", focused_app="com.example.app")
        with self.assertRaisesRegex(CtlError, "NotificationShade is on screen"):
            AppSession(d, "com.example.app").press("back")
        self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
