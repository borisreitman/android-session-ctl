"""No phone needed: a stand-in runs the recorder."""

import contextlib
import io
import json
import os
import re
import time
import unittest
from pathlib import Path
from unittest import mock

from android_session_ctl.adb import CtlError
from android_session_ctl.cli import main
from android_session_ctl.devices import Devices
from android_session_ctl.recording import Recording, has_index, session_id

from .test_core import XML, FakeDevice, FakeHelper, temp


def box(kind, body=b""):
    return (8 + len(body)).to_bytes(4, "big") + kind + body


VIDEO = box(b"ftyp", b"isom") + box(b"mdat", b"frames") + box(b"moov", b"index")


class Phone(FakeDevice):
    """A FakeDevice that also has `screenrecord`: one process, and the file it writes."""

    def __init__(self):
        super().__init__()
        self.recorder = None  # the file being written
        self.files = {}
        self.starts = True
        self.pull_fails = False

    def shell(self, command, **options):
        if command.startswith("for p in $(pidof screenrecord)"):
            if self.recorder:
                return "busy\n"
            left, self.files = list(self.files), {}
            return "".join(f"{file}\n" for file in left)
        if "nohup screenrecord" in command:
            self.launched = command
            file = re.search(r"--time-limit \d+ (\S+) >", command)[1]
            if self.starts:
                self.recorder, self.files[file] = file, VIDEO
            return "4321\n"
        if command.startswith("tr "):
            return f"screenrecord --time-limit 180 {self.recorder} " if self.recorder else ""
        if command.startswith("[ -e "):
            return "yes\n" if command.split()[2] in self.files else ""
        if command.startswith("tail "):
            return "Encoder failed\n"
        if command.startswith("kill -INT"):
            self.recorder = None
        if command.startswith("stat "):
            file = command.split()[3]
            return f"{len(self.files[file])}\n" if file in self.files else ""
        if "rm -f " in command:
            for word in command.split("rm -f ")[1].split():
                self.files.pop(word, None)
        return super().shell(command, **options)

    def adb(self, args, **options):
        if self.pull_fails:
            raise CtlError("adb failed: device offline")
        Path(args[2]).write_bytes(self.files[args[1]])
        return ""


def history(file):
    # By newlines only, as JSON Lines are: an output may hold other characters that `splitlines` would split at.
    return [json.loads(line) for line in Path(file).read_text(encoding="utf-8").split("\n") if line]


def setUpModule():
    patched = mock.patch("android_session_ctl.recording.time.sleep")
    patched.start()
    unittest.addModuleCleanup(patched.stop)


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.phone = Phone()
        self.recording = Recording(self.phone, temp(self, "cache"))
        self.folder = temp(self, "videos")

    def start(self, **options):
        return self.recording.start(**{"nickname": "desk phone", "session": "s1", "directory": self.folder, **options})

    def test_start_then_stop_leaves_a_video_and_a_history_named_alike(self):
        started = self.start()
        video, commands = Path(started["video"]), Path(started["commands"])
        self.assertRegex(video.name, r"^s1-desk_phone-\d{8}-\d{6}\.mp4$")
        self.assertEqual(commands.name, video.name.replace(".mp4", ".commands.jsonl"))
        self.assertTrue(self.recording.status()["recording"])
        with self.assertRaisesRegex(CtlError, r"already open on TEST \(session s1\)"):
            self.start(session="s2")

        stopped = self.recording.stop()
        self.assertEqual((stopped["ended"], stopped["count"]), ("stopped", 0))
        self.assertNotIn("warning", stopped)
        self.assertEqual(video.read_bytes(), VIDEO)
        self.assertEqual(self.phone.files, {}, "nothing is left on the phone")
        first, last = history(commands)
        self.assertEqual((first["event"], first["device"], first["video"]), ("start", "TEST", video.name))
        self.assertEqual(first["nickname"], "desk phone")
        self.assertEqual((last["event"], last["videoSaved"]), ("stop", True))
        self.assertEqual(self.recording.status(), {"recording": False})
        with self.assertRaisesRegex(CtlError, "No recording"):
            self.recording.stop()

    def test_one_that_ended_by_itself_is_still_collected(self):
        self.start()
        self.phone.recorder = None
        self.assertIn("record stop", self.recording.status()["note"])
        self.assertEqual(self.recording.stop()["ended"], "before stop")

    def test_a_failed_copy_can_be_tried_again(self):
        video = Path(self.start()["video"])
        self.phone.pull_fails = True
        with self.assertRaisesRegex(CtlError, "offline"):
            self.recording.stop()
        self.assertEqual(len(self.phone.files), 1)
        self.phone.pull_fails = False
        self.recording.stop()
        self.assertTrue(video.exists())

    def test_a_video_gone_from_the_phone_closes_the_recording(self):
        commands = self.start()["commands"]
        self.phone.files.clear()
        with self.assertRaisesRegex(CtlError, "no video on the phone"):
            self.recording.stop()
        self.assertFalse(history(commands)[-1]["videoSaved"])
        self.start(session="s2")

    def test_a_recorder_that_will_not_start_leaves_nothing_open(self):
        self.phone.starts = False
        with self.assertRaisesRegex(CtlError, "did not start: Encoder failed"):
            self.start()
        self.assertEqual(os.listdir(self.folder), [])
        self.assertEqual(self.recording.status(), {"recording": False})
        for bad in (0, 181, 1.5):
            with self.assertRaisesRegex(CtlError, "--time-limit"):
                self.start(time_limit=bad)

    def idle_stop(self):
        """What the helper does to a recording that has been idle."""
        self.phone.files[f"{self.phone.recorder}.idled"] = b""
        self.phone.recorder = None

    def test_one_stopped_for_being_idle_says_so_and_takes_no_more_notes(self):
        started = self.start(idle_timeout=20)
        self.assertEqual(started["idleTimeout"], 20)
        self.assertIn("echo 20 >", self.phone.launched)
        self.idle_stop()
        self.assertIn("after being idle", self.recording.status()["note"])
        with self.assertRaisesRegex(CtlError, "after being idle"):
            self.recording.annotate("too late")
        self.assertEqual(self.recording.stop()["ended"], "idle")
        self.assertEqual(self.phone.files, {}, "nothing is left on the phone")
        for bad in (4, 181, 7.5):
            with self.assertRaisesRegex(CtlError, "--idle-timeout"):
                self.start(session="s2", idle_timeout=bad)

    def test_recordings_cannot_pile_up_on_the_phone(self):
        first = self.start()
        self.assertNotIn("removedFromPhone", first)
        # Another computer, or this one with its cache lost, knows nothing of that recording.
        other = Recording(self.phone, temp(self, "other"))
        options = {"nickname": "desk phone", "session": "s2", "directory": self.folder}
        with self.assertRaisesRegex(CtlError, "Another recording.*is running"):
            other.start(**options)
        self.assertEqual(len(self.phone.files), 1, "the one being recorded is left alone")
        self.assertEqual(other.status(), {"recording": False})

        self.phone.recorder = None  # it ended, and nobody collected it
        self.assertEqual(other.start(**options)["removedFromPhone"], [Path(first["video"]).name])
        self.assertEqual(len(self.phone.files), 1)
        with self.assertRaisesRegex(CtlError, "no video on the phone"):
            self.recording.stop()

    def test_annotations_go_into_the_history_of_an_open_recording(self):
        with self.assertRaisesRegex(CtlError, "No recording"):
            self.recording.annotate("too early")
        commands = self.start(time_limit=60)["commands"]
        with self.assertRaisesRegex(CtlError, "needs some text"):
            self.recording.annotate("  ")
        added = self.recording.annotate("Now, test a button")
        self.assertEqual((added["annotated"], added["commands"]), ("Now, test a button", commands))
        entry = history(commands)[-1]
        self.assertEqual((entry["event"], entry["text"], entry["at"]), ("annotation", "Now, test a button", added["at"]))
        with mock.patch("android_session_ctl.recording.time.time", return_value=time.time() + 61):
            with self.assertRaisesRegex(CtlError, "time limit"):
                self.recording.annotate("too late")
        self.assertEqual(self.recording.stop()["count"], 0, "a note is not a command")
        self.assertEqual([e["event"] for e in history(commands)], ["start", "annotation", "stop"])

    def test_session_ids(self):
        env = {"ANDROID_SESSION_CTL_SESSION": "mine"}
        self.assertEqual(session_id("given", env), "given")
        self.assertEqual(session_id(None, env), "mine")
        self.assertRegex(session_id(None, {}), r"^[0-9a-f]{8}$")
        self.assertRegex(session_id(None, {"ANDROID_SESSION_CTL_SESSION": ""}), r"^[0-9a-f]{8}$")
        for bad in ("", "../up", "a b", "-x", "a" * 65, "a\n"):
            with self.assertRaisesRegex(CtlError, "A session ID"):
                session_id(bad, {})

    def test_an_unfinished_video_is_told_apart(self):
        file = Path(self.folder, "x.mp4")
        for data, whole in ((VIDEO, True), (box(b"ftyp") + box(b"mdat", b"x"), False), (b"", False), (b"\0" * 32, False)):
            file.write_bytes(data)
            self.assertEqual(has_index(file), whole, data)


class History(unittest.TestCase):
    def setUp(self):
        self.phone = Phone()
        # The fake screen has a password field, "pin"; give it an ordinary one too.
        self.phone.xml = XML.replace('resource-id="com.example.app:id/ok"', 'resource-id="com.example.app:id/name"')
        cache = temp(self, "cache")
        plugins = temp(self, "plugins")
        Path(plugins, "demo.py").write_text(
            """
class Plugin:
    package = "com.example.app"
    def __init__(self, asc): self.asc = asc
    def help(self): pass
    def hello(self, name): return name
    def look(self): return {"fields": self.asc.ui().matches({"id": "name"})}
    def broken(self, word): raise ValueError("cannot use " + word)
""",
            encoding="utf-8",
        )
        self.flags = ["--plugin-dir", plugins]
        for patched in (
            mock.patch.dict(os.environ, {"ANDROID_SESSION_CTL_CACHE_DIR": cache, "ANDROID_SESSION_CTL_CONFIG_DIR": temp(self, "c")}),
            mock.patch("android_session_ctl.cli.connect", lambda **options: self.phone),
            mock.patch("android_session_ctl.cli.Helper", self.helper),
            mock.patch("android_session_ctl.driver.time.sleep"),
        ):
            patched.start()
            self.addCleanup(patched.stop)
        self.folder = temp(self, "videos")
        Devices().register("test", "TEST")

    def helper(self, device):
        helper = FakeHelper(device)
        helper.require = lambda: None
        helper.set_text = lambda wanted: {"ok": True}
        return helper

    def command(self, *args):
        output = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with contextlib.redirect_stdout(output):
            code = main(list(args))
        output.seek(0)
        return code, output.read()

    def recorded(self, *commands):
        code, output = self.command("record", "start", "--session", "s1", "--dir", self.folder)
        self.assertEqual(code, 0, output)
        for args in commands:
            self.command(*args)
        code, output = self.command("record", "stop")
        self.assertEqual(code, 0, output)
        result = json.loads(output)
        self.assertRegex(Path(result["saved"]).name, r"^s1-test-\d{8}-\d{6}\.mp4$", "named by nickname, not serial")
        self.assertEqual(result["count"], len(commands))
        return history(result["commands"])[1:-1], Path(result["commands"]).read_text(encoding="utf-8")

    def test_commands_are_listed_failed_ones_too(self):
        self.command("click", "pin")  # before: not part of any recording
        entries, _ = self.recorded(("click", "pin"), ("click", "nothing"))
        self.assertEqual([(e["argv"], e["exit"]) for e in entries], [(["click", "pin"], 0), (["click", "nothing"], 1)])
        self.assertIn("Not on screen", entries[1]["error"])
        self.assertGreaterEqual(entries[0]["at"], 0)

    def test_an_annotation_is_one_line_of_its_own(self):
        def no_helper(device):  # a note must not need it
            made = self.helper(device)
            made.require = lambda: self.fail("the helper was asked for")
            return made

        code, output = self.command("record", "start", "--session", "s1", "--dir", self.folder)
        self.assertEqual(code, 0, output)
        with mock.patch("android_session_ctl.cli.Helper", no_helper):
            code, output = self.command("recording-annotation", "Test", "pressing", "--", "--yes")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.command("recording-annotation")[0], 1)
        result = json.loads(self.command("record", "stop")[1])
        self.assertEqual(result["count"], 0)
        entries = history(result["commands"])[1:-1]
        self.assertEqual([(e["event"], e["text"]) for e in entries], [("annotation", "Test pressing --yes")])

    def test_annotations_stand_among_the_commands_where_they_were_issued(self):
        self.assertEqual(self.command("record", "start", "--session", "s1", "--dir", self.folder)[0], 0)
        steps = [
            ("recording-annotation", "first"),
            ("text",),
            ("recording-annotation", "second"),
            ("recording-annotation", "third"),
            ("click", "nothing"),
            ("recording-annotation", "last"),
        ]
        for step in steps:
            self.command(*step)
        result = json.loads(self.command("record", "stop")[1])
        self.assertEqual(result["count"], 2)
        entries = history(result["commands"])[1:-1]
        self.assertEqual(
            [e.get("text") or e["argv"][0] for e in entries], ["first", "text", "second", "third", "click", "last"]
        )
        self.assertEqual([e["at"] for e in entries], sorted(e["at"] for e in entries))
        self.assertEqual([e["time"] for e in entries], sorted(e["time"] for e in entries))

    def test_what_a_command_printed_is_kept(self):
        entries, _ = self.recorded(
            ("text",),
            ("snapshot", "--text"),
            (*self.flags, "plugin.demo", "look"),  # returns elements
            ("click", "nothing"),
        )
        texts, rows, plugin, failed = entries
        self.assertIn("Row label", texts["output"])
        self.assertTrue(all(row.startswith("e") for row in rows["output"]), rows)
        self.assertEqual(plugin["output"]["fields"][0]["id"], "name")
        self.assertNotIn("output", failed)
        self.assertNotIn("1234", json.dumps(entries), "the password field's text")

    def test_a_command_after_an_idle_stop_is_not_listed(self):
        self.assertEqual(self.command("record", "start", "--session", "s1", "--dir", self.folder)[0], 0)
        self.command("text")
        self.phone.files[f"{self.phone.recorder}.idled"] = b""
        self.phone.recorder = None
        warned = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with contextlib.redirect_stderr(warned):
            self.command("text")
        warned.seek(0)
        self.assertIn("after being idle", warned.read())
        result = json.loads(self.command("record", "stop")[1])
        self.assertEqual((result["count"], result["ended"]), (1, "idle"))

    def test_text_that_looks_like_a_history_line_is_not_counted_as_one(self):
        self.phone.xml = XML.replace('text="OK"', 'text="&quot;event&quot;: &quot;command&quot;&#8232;x"')
        entries, _ = self.recorded(("text",))
        self.assertEqual(len(entries), 1)

    def test_what_may_be_secret_is_left_out(self):
        entries, text = self.recorded(
            ("type", "pin", "hunter1"),  # a password field
            ("type", "no-such-field", "hunter2"),  # a field never seen
            ("type", "--focused", "hunter3"),
            (*self.flags, "plugin.demo", "broken", "hunter4"),  # its error repeats the word
        )
        self.assertNotIn("hunter", text)
        self.assertEqual(entries[0]["argv"], ["type", "pin", "(redacted)"])
        self.assertEqual(entries[3]["error"], "(redacted)")
        self.assertEqual(entries[2]["output"], "(redacted)", "`type --focused` prints what it typed")

    def test_what_is_seen_to_be_harmless_is_kept(self):
        # The field reads back as it was, so give the text it already holds.
        entries, _ = self.recorded(("type", "name", "OK"), (*self.flags, "plugin.demo", "hello", "Ada"))
        self.assertEqual(entries[0]["argv"], ["type", "name", "OK"], entries[0])
        self.assertEqual(entries[1]["argv"][-1], "Ada")


if __name__ == "__main__":
    unittest.main()
