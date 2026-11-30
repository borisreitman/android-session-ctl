"""Recording a phone's screen, together with the history of the commands run meanwhile.

Android's `screenrecord` runs on the phone, detached, so that starting and stopping are separate commands. The resident
helper stops it when no command has run for a while. The history is written on this computer as each command finishes.
Both files' names begin with the session ID.
"""

import contextlib
import json
import os
import re
import secrets
import sys
import time
from datetime import datetime
from pathlib import Path

from .adb import CtlError, quote, write_private
from .driver import cache_directory

DIR = "/data/local/tmp/android-session-ctl"  # on the phone, open to the shell user; the helper's folder too
MAX_SECONDS = 180  # the longest every version of screenrecord accepts
IDLE_SECONDS = 10  # without a command, after which the helper stops a recording
MIN_IDLE_SECONDS = 5  # more than the time between a running command's signs of life
SESSION_VARIABLE = "ANDROID_SESSION_CTL_SESSION"
HIDDEN = "(redacted)"


def _for_filename(word):
    return re.sub(r"[^\w.-]", "_", word, flags=re.A)


def session_id(chosen=None, env=None):
    """The ID given, else the one the environment names, else a new one."""
    env = os.environ if env is None else env
    named = chosen if chosen is not None else env.get(SESSION_VARIABLE) or None
    if named is None:
        return secrets.token_hex(4)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", named):
        raise CtlError(f"A session ID is up to 64 letters, digits, '.', '_' and '-', starting with a letter or digit: '{named}'")
    return named


def _timestamp(seconds):
    return datetime.fromtimestamp(seconds).astimezone().isoformat(timespec="milliseconds")


def _append(file, entry):
    """Add one line to a history, in one write, so that commands running at once do not mix their lines."""
    line = f"{json.dumps(entry, ensure_ascii=False)}\n".encode("utf-8", "replace")
    handle = os.open(file, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(handle, line)
    finally:
        os.close(handle)


def has_index(file):
    """Whether an MP4 file has its `moov` box, which is written last: without it, nothing plays the file."""
    with open(file, "rb") as video:
        while len(header := video.read(8)) == 8:
            size, kind, read = int.from_bytes(header[:4], "big"), header[4:], 8
            if kind == b"moov":
                return True
            if size == 1:  # the size follows, in 64 bits
                size, read = int.from_bytes(video.read(8), "big"), 16
            if size < read:
                return False
            video.seek(size - read, os.SEEK_CUR)
    return False


def clear_recordings(device):
    """Remove the videos and logs earlier recordings left on the phone, so that they cannot pile up there. Returns the
    names of the videos removed, or None, with nothing removed, while one is still being recorded."""
    # One command, so that nothing comes between the look and the removal.
    answer = device.shell(
        f"for p in $(pidof screenrecord); do grep -qa {DIR}/recording- /proc/$p/cmdline && {{ echo busy; exit 0; }}; done; "
        f'for f in {DIR}/recording-*; do [ -e "$f" ] && rm -f "$f" && echo "$f"; done; true'
    ).split()
    if answer == ["busy"]:
        return None
    # As the copies on a computer are named.
    return [name.rpartition("/")[2].removeprefix("recording-") for name in answer if name.endswith(".mp4")]


class Recording:
    """The one recording a phone can have open. It stays open until `stop` has collected it."""

    stop_timeout = 15  # seconds for the recorder to finish its file

    def __init__(self, device, cache_dir=None):
        self.device = device
        self.cache_dir = Path(cache_dir) if cache_dir else cache_directory()
        # By serial, so that renaming a device does not lose its recording.
        self.state_file = self.cache_dir / f"recording-{_for_filename(device.serial)}.json"

    def load(self):
        try:
            state = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return state or None

    def _running(self, pid, remote):
        # By its command line, since the process id may be another program's by now.
        return remote in self.device.shell(f"tr '\\0' ' ' </proc/{int(pid)}/cmdline 2>/dev/null || true")

    def idled(self, state):
        """Whether the helper stopped this recording for being idle."""
        return bool(self.device.shell(f"[ -e {quote(state['remote'] + '.idled')} ] && echo yes || true").strip())

    def _remove(self, remote):
        """The command that removes a recording's files from the phone."""
        return "rm -f " + " ".join(quote(remote + end) for end in ("", ".log", ".idle", ".idled"))

    def start(self, nickname, session=None, directory=None, time_limit=MAX_SECONDS, idle_timeout=IDLE_SECONDS):
        if not (isinstance(time_limit, int) and 1 <= time_limit <= MAX_SECONDS):
            raise CtlError(f"--time-limit takes whole seconds, from 1 to {MAX_SECONDS}")
        if not (isinstance(idle_timeout, int) and MIN_IDLE_SECONDS <= idle_timeout <= MAX_SECONDS):
            raise CtlError(f"--idle-timeout takes whole seconds, from {MIN_IDLE_SECONDS} to {MAX_SECONDS}")
        session = session_id(session)
        began = time.time()
        stem = f"{session}-{_for_filename(nickname)}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(began))}"
        folder = Path(directory or ".").absolute()
        video, history = folder / f"{stem}.mp4", folder / f"{stem}.commands.jsonl"
        self.cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:  # claim the phone, against another `start` at the same moment
            os.close(os.open(self.state_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        except FileExistsError:
            open_one = self.load()
            if open_one:
                raise CtlError(
                    f"A recording is already open on {self.device.serial} (session {open_one['session']}). Run `record stop` first."
                ) from None
            raise CtlError(f"A recording is being started, or a start was cut off. If it was, delete {self.state_file}") from None

        remote = f"{DIR}/recording-{stem}.mp4"
        pid = None
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if video.exists() or history.exists():
                raise CtlError(f"Not overwriting {video if video.exists() else history}")
            removed = clear_recordings(self.device)
            if removed is None:
                raise CtlError(
                    f"Another recording, not started from here, is running on {self.device.serial}. Try again when it has ended."
                )
            began = time.time()
            answer = self.device.shell(
                f"mkdir -p {DIR} || exit 1; echo {idle_timeout} >{quote(remote + '.idle')}; "
                f"nohup screenrecord --time-limit {time_limit} {quote(remote)} "
                f">{quote(remote + '.log')} 2>&1 </dev/null & echo $!"
            ).strip()
            if not answer.isdigit():
                raise CtlError(f"The recorder did not start: {answer or 'no answer'}")
            pid = int(answer)
            self._confirm_started(pid, remote)
            state = {
                "session": session, "pid": pid, "remote": remote, "video": str(video), "history": str(history),
                "started": began, "timeLimit": time_limit, "idleTimeout": idle_timeout,
            }  # fmt: skip
            _append(history, {
                "event": "start", "session": session, "device": self.device.serial, "nickname": nickname,
                "time": _timestamp(began),
                "video": video.name, "timeLimit": time_limit, "idleTimeout": idle_timeout,
            })  # fmt: skip
            write_private(self.state_file, json.dumps(state))
        except BaseException:
            self.state_file.unlink(missing_ok=True)
            if pid is not None:
                self.device.shell(f"kill -INT {pid} 2>/dev/null; {self._remove(remote)}")
            raise
        return {
            "recording": True, "session": session, "video": str(video), "commands": str(history), "timeLimit": time_limit,
            "idleTimeout": idle_timeout,
            **({"removedFromPhone": removed} if removed else {}),
        }  # fmt: skip

    def _confirm_started(self, pid, remote):
        for _ in range(20):
            time.sleep(0.25)
            if not self._running(pid, remote):
                break
            if self.device.shell(f"[ -e {quote(remote)} ] && echo yes || true").strip():
                return
        log = self.device.shell(f"tail -n 3 {quote(remote + '.log')} 2>/dev/null || true").strip()
        raise CtlError(f"The recorder did not start{f': {log}' if log else ''}")

    def status(self):
        state = self.load()
        if not state:
            return {"recording": False}
        running = self._running(state["pid"], state["remote"])
        result = {
            "recording": running,
            "session": state["session"],
            "video": state["video"],
            "commands": state["history"],
            "seconds": round(time.time() - state["started"], 1),
            "timeLimit": state["timeLimit"],
        }
        if not running:
            why = " after being idle" if self.idled(state) else ""
            result["note"] = f"The recorder has ended{why}. Run `record stop` to collect the video."
        return result

    def annotate(self, text, issued=None):
        """Add a note to the history, for whoever reads it, as of when it was `issued` (a `time.time()`; now if not
        said)."""
        if not text.strip():
            raise CtlError("An annotation needs some text")
        state = self.load()
        if not state:
            raise CtlError(f"No recording on {self.device.serial}. Start one with `record start`.")
        issued = time.time() if issued is None else issued
        if issued - state["started"] > state["timeLimit"]:
            raise CtlError("The recording reached its time limit; this annotation is not in it. Run `record stop`.")
        if self.idled(state):
            raise CtlError("The recording was stopped after being idle; this annotation is not in it. Run `record stop`.")
        at = round(max(0, issued - state["started"]), 1)
        _append(state["history"], {"event": "annotation", "at": at, "time": _timestamp(issued), "text": text})
        return {"annotated": text, "at": at, "commands": state["history"]}

    def stop(self):
        """Stop the recorder if it still runs, and move the video here. If the transfer fails, `stop` can be repeated."""
        state = self.load()
        if not state:
            raise CtlError(f"No recording on {self.device.serial}. Start one with `record start`.")
        pid, remote, video, history = state["pid"], state["remote"], Path(state["video"]), state["history"]
        idled = self.idled(state)
        ended = "idle" if idled else "before stop"  # its time limit, a reboot, ...
        if self._running(pid, remote):
            if not idled:  # else it is finishing: a second signal would cut the file short
                self.device.shell(f"kill -INT {int(pid)}")
                ended = "stopped"
            end = time.monotonic() + self.stop_timeout
            while self._running(pid, remote):
                if time.monotonic() > end:
                    raise CtlError("The recorder did not stop. Run `record stop` again.")
                time.sleep(0.25)

        size = self.device.shell(f"stat -c %s {quote(remote)} 2>/dev/null || true").strip()
        if not size.isdigit() or size == "0":
            self._close(state, ended, saved=False)
            raise CtlError(f"There is no video on the phone. The recording is closed; its commands are in {history}")
        video.parent.mkdir(parents=True, exist_ok=True)
        self.device.adb(["pull", remote, str(video)], timeout=600)
        if not video.exists() or video.stat().st_size != int(size):
            raise CtlError("The video was not copied whole. It is still on the phone; run `record stop` again.")
        playable = has_index(video)
        count = self._close(state, ended, saved=True)
        result = {
            "saved": str(video), "commands": history, "session": state["session"], "bytes": int(size), "count": count,
            "ended": ended,
        }  # fmt: skip
        if not playable:
            result["warning"] = "The recorder did not finish the file, so it may not play."
        return result

    def _close(self, state, ended, saved):
        """Finish the history, remove the phone's copy and forget the recording. Returns how many commands it has."""
        _append(state["history"], {"event": "stop", "time": _timestamp(time.time()), "ended": ended, "videoSaved": saved})
        remote = state["remote"]
        self.device.shell(self._remove(remote))
        self.state_file.unlink(missing_ok=True)
        with open(state["history"], encoding="utf-8") as history:
            return sum(json.loads(line)["event"] == "command" for line in history)


class Journal:
    """What one command line did and printed, for the history of a recording open on its phone.

    Text that may be a secret is left out: what `type` is given, unless the field is seen not to be a password field;
    and a plugin method's arguments, if it fails or types into anything else. The error and the output of such a command
    are left out too, since they can repeat it.
    """

    def __init__(self, argv):
        self.argv = list(argv)
        self.began = time.time()
        self.driver = None
        self.recording = None
        self.private = []
        self.needs_success = False
        self.output = None  # what the command printed: a JSON value, or a list of lines
        self.held = contextlib.ExitStack()  # what lasts as long as the command

    def hide(self, words, needs_success=False):
        """Words that go into the history only if the command proves them harmless. A command that must also succeed
        (a plugin's, which may fail before it types) need not type anything; otherwise something must be typed."""
        self.private = list(words)
        self.needs_success = needs_success

    def watch(self, driver):
        """Note the driver the command uses, and the recording that is open on its phone as it begins. Until `finish`,
        the command keeps that recording from being taken for idle."""
        self.driver = driver
        recording = Recording(driver.device, driver.cache_dir)
        state = recording.load()
        if not state:
            return
        if self.began - state["started"] > state["timeLimit"]:
            print("The recording reached its time limit; this command is not in it. Run `record stop`.", file=sys.stderr)
            return
        self.held.enter_context(driver.helper.kept_awake())
        if recording.idled(state):
            print("The recording was stopped after being idle; this command is not in it. Run `record stop`.", file=sys.stderr)
            return
        self.recording = state

    def finish(self, code, error=None):
        self.held.close()
        if not self.recording:
            return
        plain = self.driver.typed_plain
        if self.needs_success:
            harmless = code == 0 and all(plain)
        else:
            harmless = bool(plain) and all(plain)
        private = set() if harmless else set(self.private)
        entry = {
            "event": "command",
            "at": round(max(0, self.began - self.recording["started"]), 1),  # seconds into the video, about
            "time": _timestamp(self.began),
            "argv": [HIDDEN if word in private else word for word in self.argv],
            "exit": code,
            "seconds": round(time.time() - self.began, 1),
        }
        # Either can repeat what was to be typed.
        if self.output is not None:
            entry["output"] = HIDDEN if private else self.output
        if error:
            entry["error"] = HIDDEN if private else error
        try:
            _append(self.recording["history"], entry)
        except OSError as err:  # the command has been done all the same
            print(f"Not added to the recording's history: {err}", file=sys.stderr)
