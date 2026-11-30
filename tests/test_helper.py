"""No phone needed: the helper's computer side against a stand-in, and the driver's use of it."""

import base64
import json
import os
import socket
import threading
import time
import unittest
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from android_session_ctl.adb import CtlError
from android_session_ctl.driver import Driver
from android_session_ctl.helper import (
    PORT, SOURCE, UNSIGNED, Helper, computer_key, encode_public_key, exchange, expected_version, to_sign,
)  # fmt: skip

from .test_core import temp


class StandIn:
    """What helper/Helper.java does with a connection."""

    def __init__(self, cli_key, answer=lambda request: {"ok": True}):
        self.own = Ed25519PrivateKey.generate()
        self.helper_key = encode_public_key(self.own.public_key())
        self.cli = serialization.load_der_public_key(base64.b64decode(cli_key))
        self.answer = answer
        self.requests = []
        self.server = socket.create_server(("127.0.0.1", 0))
        self.server.settimeout(0.05)  # so that `close` can end the thread
        self.port = self.server.getsockname()[1]
        self.closing = threading.Event()
        self.thread = threading.Thread(target=self._accept, daemon=True)
        self.thread.start()

    def _accept(self):
        while not self.closing.is_set():
            try:
                connection, _ = self.server.accept()
            except TimeoutError:
                continue
            connection.settimeout(None)
            threading.Thread(target=self._serve, args=(connection,), daemon=True).start()

    def _serve(self, connection):
        with connection, connection.makefile("rwb") as stream:

            def reply(message):
                stream.write(f"{json.dumps(message)}\n".encode())
                stream.flush()

            line = stream.readline()
            if not line:
                return
            theirs, mine = json.loads(line)["nonce"], "helper-nonce"
            reply({"nonce": mine, "signature": base64.b64encode(self.own.sign(to_sign("helper", theirs, mine))).decode()})
            line = stream.readline()
            if not line:
                return
            message = json.loads(line)
            try:
                self.cli.verify(base64.b64decode(message["signature"]), to_sign("cli", theirs, mine, message["request"]))
            except InvalidSignature:
                reply({"ok": False, "code": "key"})
                return
            self.requests.append(json.loads(message["request"]))
            reply(self.answer(self.requests[-1]))

    def close(self):
        self.closing.set()
        self.thread.join()
        self.server.close()


class Signing(unittest.TestCase):
    def test_the_computers_key_is_made_once_and_only_its_owner_can_read_it(self):
        directory = temp(self, "key")
        first = computer_key(directory)
        self.assertEqual(computer_key(directory).public_key, first.public_key)
        self.assertEqual(os.stat(Path(directory, "helper-key.pem")).st_mode & 0o777, 0o600)

    def test_a_request_is_signed_and_sent_only_to_what_signs_as_the_helper(self):
        mine = computer_key(temp(self, "key"))
        helper = StandIn(mine.public_key)
        self.addCleanup(helper.close)
        answer = exchange(helper.port, mine.private_key, helper.helper_key, {"op": "ping"}, 2)
        self.assertEqual(answer, {"ok": True})

        impostor = encode_public_key(Ed25519PrivateKey.generate().public_key())
        with self.assertRaisesRegex(Exception, "not the helper") as caught:
            exchange(helper.port, mine.private_key, impostor, {"op": "set-text", "text": "private"}, 2)
        self.assertFalse(caught.exception.sent)
        self.assertEqual(helper.requests, [{"op": "ping"}], "nothing else reached it")

        stranger = computer_key(temp(self, "key"))
        self.assertEqual(exchange(helper.port, stranger.private_key, helper.helper_key, {"op": "stop"}, 2)["code"], "key")
        helper.close()
        with self.assertRaises(Exception) as caught:
            exchange(helper.port, mine.private_key, helper.helper_key, {"op": "ping"}, 2)
        self.assertFalse(caught.exception.sent)

    def test_no_answer_says_whether_the_request_had_gone(self):
        mine = computer_key(temp(self, "key"))
        release = threading.Event()
        helper = StandIn(mine.public_key, answer=lambda request: release.wait(5) and {"ok": True})
        self.addCleanup(helper.close)
        self.addCleanup(release.set)
        with self.assertRaisesRegex(Exception, "no answer in 300 ms") as caught:
            exchange(helper.port, mine.private_key, helper.helper_key, {"op": "tap"}, 0.3)
        self.assertTrue(caught.exception.sent)

    def test_the_source_says_its_version_and_has_the_line_the_key_is_put_in(self):
        source = SOURCE.read_text(encoding="utf-8")
        self.assertGreaterEqual(expected_version(source), 1)
        self.assertIn(UNSIGNED, source)


class FakePhone:
    """A phone as the Helper class sees it: a process that may be running, and forwards."""

    serial = "TEST"

    def __init__(self, running=False, starts=True, installed=True):
        self.running, self.starts, self.installed = running, starts, installed
        self.spawned = self.killed = 0
        self.forwards = []
        self.left = []  # recordings left on the phone

    def shell(self, command, **options):
        if command.startswith("for p in $(pidof screenrecord)"):
            left, self.left = self.left, []
            return "".join(f"{file}\n" for file in left)
        if command.startswith("pidof"):
            return "42\n" if self.running else ""
        if "kill -9" in command:
            self.running = False
            self.killed += 1
        if "nohup" in command:
            self.spawned += 1
            self.running = self.starts
        if command.endswith("echo yes || true"):
            return "yes\n" if self.installed else ""
        if "helper.pub" in command:
            return "key-of-the-helper\n" if self.running else ""
        return ""

    def adb(self, args, **options):
        _, action, *rest = args
        if action == "--list":
            return "\n".join(self.forwards)
        if action == "--no-rebind":
            self.forwards.append(f"{self.serial} {rest[0]} {rest[1]}")
        if action == "--remove":
            self.forwards = [f for f in self.forwards if f" {rest[0]} " not in f]
        return ""


class Refusal(Exception):
    def __init__(self, sent):
        super().__init__("no answer")
        self.sent = sent


def client(case, stopped=False, fail=(), **options):
    state = FakePhone(**options)
    asked = []
    warnings = []
    failures = list(fail)

    def send(port, private_key, helper_key, request, timeout):
        if not state.running:
            raise Refusal(sent=False)
        if request["op"] == "ping":
            return {"ok": True, "version": expected_version()}
        asked.append(request["op"])
        if failures:
            raise Refusal(sent=failures.pop(0))
        return {"ok": True, "id": "1", "seq": 1, "xml": "<hierarchy />"}

    helper = Helper(
        state, cache_dir=temp(case, "cache"), config_dir=temp(case, "config"), send=send, start_timeout=0, warn=warnings.append
    )
    helper.devices.register(state.serial, state.serial)
    if stopped:
        helper.save(stopped=True)
    return helper, state, asked, warnings


class Client(unittest.TestCase):
    def test_one_stopped_or_not_installed_is_an_error_and_nothing_is_started(self):
        for options, why in (({"stopped": True}, "helper is stopped"), ({"installed": False}, "not installed")):
            helper, state, asked, _ = client(self, **options)
            for request in (helper.require, helper.dump, lambda: helper.tap("1", [1, 1])):
                with self.assertRaisesRegex(CtlError, why) as caught:
                    request()
                self.assertNotIn("may or may not", str(caught.exception))
            self.assertEqual((state.spawned, asked), (0, []))

    def test_during_a_recording_it_hears_from_a_command_until_the_end(self):
        helper, state, _, _ = client(self, running=True)
        heard = []
        send = helper.send
        helper.send = lambda *args: heard.append(args[3]["op"]) or send(*args)
        with helper.kept_awake(every=0.01):
            end = time.monotonic() + 5
            while len(heard) < 4 and time.monotonic() < end:
                time.sleep(0.01)
        self.assertGreaterEqual(len(heard), 5, "at the start, while it runs, and at the end")
        self.assertEqual((set(heard), state.spawned), ({"ping"}, 0))

    def test_keeping_it_awake_never_starts_it(self):
        for options in ({}, {"running": True, "stopped": True}):
            helper, state, asked, _ = client(self, **options)
            with helper.kept_awake(every=0.01):
                pass
            self.assertEqual((state.spawned, asked), (0, []))

    def test_a_start_removes_the_recordings_left_on_the_phone(self):
        helper, state, _, warnings = client(self)
        state.left = ["/data/recording-s1-a.mp4", "/data/recording-s1-a.mp4.log"]
        helper.require()
        self.assertEqual((state.left, state.spawned), ([], 1))
        self.assertEqual(warnings, ["removed from the phone, never collected: s1-a.mp4"])

        state.left = ["/data/recording-s2-a.mp4"]
        helper.ready = False
        helper.require()  # it is running, so this starts nothing
        self.assertEqual(len(state.left), 1)

    def test_one_that_is_down_is_started_on_the_same_port_each_time(self):
        helper, state, asked, _ = client(self)
        self.assertTrue(helper.dump())
        self.assertEqual((state.spawned, asked), (1, ["dump"]))
        self.assertEqual(state.forwards, [f"TEST tcp:{PORT} localabstract:android-session-ctl-helper"])
        state.running = False  # idle exit
        self.assertTrue(helper.dump())
        self.assertEqual(state.spawned, 2)

    def test_one_that_will_not_start_is_an_error(self):
        helper, state, _, _ = client(self, starts=False)
        with self.assertRaisesRegex(CtlError, "did not start"):
            helper.dump()
        with self.assertRaisesRegex(CtlError, "did not start"):
            helper.dump()
        self.assertEqual(state.spawned, 2, "each time it is tried again")

    def test_one_given_up_on_is_started_again_by_the_next_request(self):
        helper, state, asked, _ = client(self, running=True, fail=[True])
        with self.assertRaises(CtlError):
            helper.tap("1", [1, 1])
        self.assertTrue(helper.dump())
        self.assertEqual((state.spawned, asked), (1, ["tap", "dump"]))

    def test_a_tap_that_had_been_sent_is_not_sent_again_one_that_had_not_is(self):
        helper, state, asked, _ = client(self, running=True, fail=[True])
        with self.assertRaisesRegex(CtlError, "may or may not have happened"):
            helper.tap("1", [1, 1])
        self.assertEqual(asked, ["tap"])
        self.assertFalse(state.running, "ended, so that it lets go of UI Automation")

        helper, _, asked, _ = client(self, running=True, fail=[False])
        self.assertTrue(helper.tap("1", [1, 1]))
        self.assertEqual(asked, ["tap", "tap"])

        helper, _, _, _ = client(self, running=True, fail=[True])
        self.assertTrue(helper.dump(), "looking again does no harm")

    def test_each_phone_keeps_a_port_of_its_own_whichever_is_connected(self):
        shared = temp(self, "config")

        def phone(serial, forwards=()):
            """A new command, for this phone, with these forwards on the computer."""
            state = FakePhone(running=True)
            state.serial = serial
            state.forwards = list(forwards)
            helper = Helper(state, cache_dir=temp(self, "cache"), config_dir=shared)
            helper.devices.register(serial, serial)
            return helper, state

        # One at a time, so each port is free when the other phone comes.
        self.assertEqual(phone("A")[0].forward(), PORT)
        self.assertEqual(phone("B")[0].forward(), PORT + 1)
        b, state = phone("B")
        self.assertEqual(b.forward(), PORT + 1)
        self.assertEqual(state.forwards, [f"B tcp:{PORT + 1} localabstract:android-session-ctl-helper"])
        self.assertEqual(phone("A")[0].forward(), PORT)
        self.assertEqual(b.devices.load(), {"A": {"serial": "A", "port": PORT}, "B": {"serial": "B", "port": PORT + 1}})

        # A new phone passes over a port something else holds; one that has a port is not moved off it.
        held = f"X tcp:{PORT + 2} localabstract:other"
        self.assertEqual(phone("C", [held])[0].forward(), PORT + 3)
        with self.assertRaisesRegex(CtlError, "this phone's port"):
            phone("A", [f"X tcp:{PORT} localabstract:other"])[0].forward()
        self.assertEqual(b.devices.load()["A"]["port"], PORT)

    def test_a_forward_a_phone_already_has_becomes_its_port(self):
        helper, state, _, _ = client(self)
        state.forwards.append("TEST tcp:9000 localabstract:android-session-ctl-helper")
        self.assertEqual(helper.forward(), 9000)
        self.assertEqual(helper.port(), 9000)

    def test_a_chosen_port_that_is_taken_or_another_phones_is_refused_and_not_kept(self):
        helper, state, _, _ = client(self, running=True)
        helper.forward()
        state.forwards.append("OTHER tcp:9000 localabstract:android-session-ctl-helper")
        with self.assertRaisesRegex(CtlError, "already forwards"):
            helper.use_port(9000)
        with helper.devices.changing() as devices:
            devices["away"] = {"serial": "AWAY", "port": 9002}
        with self.assertRaisesRegex(CtlError, "kept for the device away"):
            helper.use_port(9002)
        self.assertEqual(helper.port(), PORT)
        helper.use_port(9001)
        self.assertEqual(helper.port(), 9001)
        self.assertNotIn(f"TEST tcp:{PORT} localabstract:android-session-ctl-helper", state.forwards)

    def test_a_port_is_added_to_a_device_that_was_named_by_hand(self):
        helper, _, _, _ = client(self)
        helper.devices.file.write_text('{"mine": {"serial": "TEST", "note": "desk"}}')
        self.assertIsNone(helper.port())
        self.assertEqual(helper.forward(), PORT)
        self.assertEqual(helper.devices.load(), {"mine": {"serial": "TEST", "note": "desk", "port": PORT}})
        helper.use_port(9001)
        self.assertEqual(helper.devices.load()["mine"], {"serial": "TEST", "note": "desk", "port": 9001})

    def test_a_phone_that_is_not_registered_gets_no_port(self):
        helper, state, _, _ = client(self)
        helper.devices.file.write_text("{}")
        for action in (helper.forward, lambda: helper.use_port(9001), helper.require):
            with self.assertRaisesRegex(CtlError, "TEST is not registered"):
                action()
        self.assertEqual((state.forwards, helper.devices.load()), ([], {}))

    def test_through_the_real_exchange(self):
        state = FakePhone(running=True)
        helper = Helper(state, cache_dir=temp(self, "cache"), config_dir=temp(self, "config"))
        stand_in = StandIn(
            helper.key().public_key,
            answer=lambda r: {"ok": True, "version": expected_version(), "id": "1", "seq": 2, "xml": "<hierarchy />"},
        )
        self.addCleanup(stand_in.close)
        state.forwards.append(f"TEST tcp:{stand_in.port} localabstract:android-session-ctl-helper")
        with helper.devices.changing() as devices:
            devices["TEST"] = {"serial": "TEST", "port": stand_in.port}
        helper.save(helperKey=stand_in.helper_key)
        self.assertEqual(helper.dump()["seq"], 2)
        self.assertEqual([r["op"] for r in stand_in.requests], ["ping", "dump"])


def screen_xml(text=""):
    return (
        '<hierarchy><node resource-id="a.b:id/field" class="android.widget.EditText" package="a.b" '
        f'text="{text}" focused="true" clickable="true" bounds="[0,0][100,100]" /></hierarchy>'
    )


def driven(case, taps=(True,), set_answer={"ok": True}):
    """A driver with a stand-in helper; `taps` are its answers to tap, in turn."""
    log = []
    answers = list(taps)
    text = ""

    class Device:
        serial = "TEST"

        def shell(self, command, **options):
            nonlocal text
            if command.startswith("input "):
                log.append(command)
            if command.startswith("input text"):
                text = command.removeprefix("input text ")
            return ""

    class StandInHelper:
        def dump(self, **options):
            log.append(f"dump {options}")
            return {"xml": screen_xml(text), "id": "7", "seq": 3}

        def tap(self, dump, point):
            log.append(f"tap {dump} {point}")
            return answers.pop(0) if len(answers) > 1 else answers[0]

        def set_text(self, field):
            nonlocal text
            log.append(f"set {field['text']}")
            if set_answer and set_answer["ok"]:
                text = field["text"]
            return set_answer

        def changed(self, after, ms):
            nonlocal text
            log.append(f"changed {after} {ms}")
            text = "done"
            return True

    return Driver(Device(), StandInHelper(), cache_dir=temp(case, "cache")), log


class DriverWithHelper(unittest.TestCase):
    def test_taps_through_the_helper_looking_again_while_the_screen_changes(self):
        d, log = driven(self, taps=[False, True])
        d.click("field")
        self.assertEqual([line for line in log if not line.startswith("dump")], ["tap 7 [50, 50]"] * 2)

        d, log = driven(self, taps=[False])
        with self.assertRaisesRegex(CtlError, "kept changing"):
            d.click("field")
        self.assertFalse([line for line in log if line.startswith("input")])

    def test_the_helper_sets_any_text_and_where_it_cannot_keys_are_used(self):
        d, log = driven(self)
        self.assertTrue(d.type("field", "café 😀")["verified"])
        self.assertFalse([line for line in log if line.startswith(("input text", "input key"))])

        refused = {"ok": False, "reason": "not editable"}
        d, log = driven(self, set_answer=refused)
        self.assertTrue(d.type("field", "plain")["verified"])
        self.assertIn("input text plain", log)
        with self.assertRaisesRegex(CtlError, "not editable.*ASCII"):
            driven(self, set_answer=refused)[0].type("field", "é")

    def test_waiting_on_the_screen_alone_follows_its_changes(self):
        d, log = driven(self)
        d.wait(text=["done"], timeout=5)  # no interval given
        self.assertEqual(log, ["dump {'quiet': 0}", "changed 3 1000", "dump {'quiet': 0}"])


if __name__ == "__main__":
    unittest.main()
