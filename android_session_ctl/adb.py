"""Finding adb, choosing a device and running commands on it."""

import os
import re
import subprocess
from pathlib import Path


class CtlError(Exception):
    def __init__(self, message, exit_code=1):
        super().__init__(message)
        self.exit_code = exit_code


def sdk_roots(env=None):
    """Where the Android SDK may be, the likeliest first."""
    env = os.environ if env is None else env
    home = Path.home()
    roots = [env.get("ANDROID_HOME"), env.get("ANDROID_SDK_ROOT"), home / "Library" / "Android" / "sdk", home / "Android" / "Sdk"]
    return [Path(root) for root in roots if root]


def find_adb(env=None):
    env = os.environ if env is None else env
    if env.get("ADB"):
        return env["ADB"]
    for root in sdk_roots(env):
        path = root / "platform-tools" / "adb"
        if path.exists():
            return str(path)
    return "adb"  # on PATH


def run(file, args, *, binary=False, timeout=60, env=None, name=None):
    """Run a program on this computer and return its stdout. `name` is what errors call it, when it is not adb."""
    what = name or "adb"
    try:
        # No stdin: `adb shell` would otherwise take the caller's.
        done = subprocess.run([file, *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, env=env)
    except FileNotFoundError:
        message = f"{name}: {file} not found" if name else f"adb not found ({file}). Set $ADB or $ANDROID_HOME."
        raise CtlError(message) from None
    except subprocess.TimeoutExpired:
        raise CtlError(f"{what} timed out: {' '.join(args)}") from None
    except OSError as err:
        raise CtlError(f"{what} failed: {err}") from None
    if done.returncode:
        detail = (done.stderr.strip() or done.stdout.strip()).decode("utf-8", "replace")
        raise CtlError(f"{what} failed: {detail or f'exit status {done.returncode}'}")
    # Decoded here, so that line endings are left as they came.
    return done.stdout if binary else done.stdout.decode("utf-8", "replace")


def write_private(path, text):
    """Write a file that, when it is new, only its owner can read."""
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as file:
        file.write(text)


def quote(word):
    """Quote one word for the shell on the device."""
    s = str(word)
    if re.fullmatch(r"[A-Za-z0-9_@%+=:,./-]+", s):
        return s
    return "'" + s.replace("'", "'\\''") + "'"


def parse_devices(output):
    devices = []
    for line in output.split("\n"):
        m = re.match(r"(\S+)\s+(device|unauthorized|offline|recovery|sideload|bootloader|no permissions)\b(.*)$", line.strip())
        if not m:
            continue
        extra = dict(re.findall(r"(\w+):(\S+)", m[3]))
        devices.append({"serial": m[1], "state": m[2], "model": extra.get("model"), "product": extra.get("product")})
    return devices


def list_devices(adb=None):
    return parse_devices(run(adb or find_adb(), ["devices", "-l"]))


def _describe(device):
    model = f" ({device['model']})" if device["model"] else ""
    state = "" if device["state"] == "device" else f" [{device['state']}]"
    return f"{device['serial']}{model}{state}"


def choose_device(devices, wanted=None, nicknames=None):
    """Pick the device to drive. Never guesses between several. `nicknames` is {nickname: serial}; a nickname means
    that device alone, connected or not."""
    names = ", ".join(map(_describe, devices)) or "(none)"
    if wanted and wanted in (nicknames or {}):
        serial = nicknames[wanted]
        hits = [d for d in devices if d["serial"] == serial]
        if not hits:
            raise CtlError(f"'{wanted}' ({serial}) is not connected. Connected: {names}")
    elif wanted:
        w = wanted.lower()
        hits = [d for d in devices if d["serial"] == wanted] or [
            d for d in devices if d["serial"].lower().startswith(w) or (d["model"] or "").lower().startswith(w)
        ]
        if not hits:
            raise CtlError(f"No device matches '{wanted}'. Connected: {names}")
        if len(hits) > 1:
            raise CtlError(f"'{wanted}' matches several devices: {', '.join(map(_describe, hits))}")
    else:
        if not devices:
            raise CtlError("No device connected. Connect a phone with USB debugging on, or start an emulator.")
        if len(devices) > 1:
            raise CtlError(f"Several devices; choose one with --device <nickname|serial|model> (or $ANDROID_SESSION_CTL_DEVICE): {names}")
        hits = devices
    device = hits[0]
    if device["state"] != "device":
        hint = " Accept the USB debugging prompt on the phone." if device["state"] == "unauthorized" else ""
        raise CtlError(f"Device {device['serial']} is {device['state']}.{hint}")
    return device


class Device:
    def __init__(self, adb_path, serial):
        self.serial = serial
        self._adb = adb_path

    def adb(self, args, **options):
        """An adb command on this device; returns its stdout."""
        return run(self._adb, ["-s", self.serial, *args], **options)

    def shell(self, command_line, **options):
        """Run a command line in the device's shell and return its stdout."""
        return self.adb(["shell", command_line], **options)

    def exec_out(self, command_line, **options):
        """Like shell, but byte exact (screenshots, dumps)."""
        return self.adb(["exec-out", command_line], **options)


def connect(wanted=None, env=None, nicknames=None):
    env = os.environ if env is None else env
    adb = find_adb(env)
    wanted = wanted or env.get("ANDROID_SESSION_CTL_DEVICE") or env.get("ANDROID_SERIAL")
    return Device(adb, choose_device(list_devices(adb), wanted, nicknames)["serial"])
