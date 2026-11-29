"""The devices this computer knows, much like the hosts in ~/.ssh/config: a nickname, then its properties.

    devices.json, in the configuration directory
    {"s22": {"serial": "R5CTA01114F", "port": 8767}}

A device cannot be used until it is here: `register-device` adds it, or the file may be edited by hand. `serial` is
the one `adb` shows, and is required. `port` is the one on this computer that leads to the device's helper; it is
filled in at registration if the device is connected, else when it is first used.
"""

import contextlib
import fcntl
import json
import os
import re
from pathlib import Path

from .adb import CtlError, write_private
from .plugins import config_directory

FILE = "devices.json"
OLD_FILE = "helper-ports.json"  # {serial: port}, as earlier versions kept it


def _check(devices):
    """Raise ValueError unless every nickname leads to one device, and each serial and port is one device's."""
    if not isinstance(devices, dict):
        raise ValueError("it must hold an object: {nickname: {properties}}")
    serials, ports = {}, {}
    for name, device in devices.items():
        if not isinstance(device, dict) or not isinstance(device.get("serial"), str) or not device["serial"]:
            raise ValueError(f'"{name}" needs "serial": "<as adb shows it>"')
        port = device.get("port")
        if "port" in device and not (type(port) is int and 0 < port <= 65535):
            raise ValueError(f'"{name}": "port" must be a number up to 65535')
        for seen, value, what in ((serials, device["serial"], "serial"), (ports, port, "port")):
            if value is None:
                continue
            if value in seen:
                raise ValueError(f'"{seen[value]}" and "{name}" have the same {what}')
            seen[value] = name
    for name in devices:
        if name in serials and serials[name] != name:
            raise ValueError(f'the nickname "{name}" is the serial of "{serials[name]}"')


class Devices:
    def __init__(self, config_dir=None):
        self.config_dir = Path(config_dir) if config_dir else config_directory()
        self.file = self.config_dir / FILE

    def load(self):
        """{nickname: {"serial", "port"?, ...}}"""
        if not self.file.exists() and (self.config_dir / OLD_FILE).exists():
            with self._locked():
                self._convert()
        return self._read()

    def _read(self):
        try:
            devices = json.loads(self.file.read_text(encoding="utf-8"))
            _check(devices)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as err:
            raise CtlError(f"Cannot read the devices in {self.file}: {err}") from None
        return devices

    def require(self, serial, devices=None):
        """(nickname, properties) of the device with this serial; CtlError if it has not been registered."""
        devices = self.load() if devices is None else devices
        found = next(((name, device) for name, device in devices.items() if device["serial"] == serial), None)
        if not found:
            raise CtlError(
                f"The device {serial} is not registered. Run `android-session-ctl register-device <nickname> {serial}`."
            )
        return found

    def register(self, nickname, serial, port=None, claim=None):
        """Define a device, or rename one already defined, keeping its properties. `claim` is called with a chosen
        port before anything is saved. Returns (the nickname it had, its properties)."""
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", nickname):
            raise CtlError(
                f"A nickname is up to 64 letters, digits, '.', '_' and '-', starting with a letter or digit: '{nickname}'"
            )
        if not re.fullmatch(r"\S+", serial):
            raise CtlError(f"Not a serial number: '{serial}'")
        if port is not None and not (isinstance(port, int) and 1024 <= port <= 65535):
            raise CtlError("--port takes a number from 1024 to 65535")
        with self.changing() as devices:
            holder = devices.get(nickname)
            if holder and holder["serial"] != serial:
                raise CtlError(f"'{nickname}' is already the device {holder['serial']} (see {self.file})")
            before = next((name for name, device in devices.items() if device["serial"] == serial), None)
            device = devices.pop(before) if before else {"serial": serial}
            if port is not None:
                owner = next((name for name, other in devices.items() if other.get("port") == port), None)
                if owner:
                    raise CtlError(f"port {port} is kept for the device {owner} (see {self.file})")
                if claim:
                    claim(port)
                device["port"] = port
            devices[nickname] = device
        return before, device

    def nicknames(self):
        """{nickname: serial}"""
        return {name: device["serial"] for name, device in self.load().items()}

    def find(self, serial):
        """(nickname, properties) of the device with this serial, or (None, None)."""
        return next(((name, device) for name, device in self.load().items() if device["serial"] == serial), (None, None))

    @contextlib.contextmanager
    def changing(self):
        """The devices, to change: by one command at a time, and saved if the block succeeds."""
        with self._locked():
            self._convert()
            devices = self._read()
            yield devices
            self._write(devices)

    @contextlib.contextmanager
    def _locked(self):
        self.config_dir.mkdir(parents=True, exist_ok=True)
        with open(self.config_dir / f"{FILE}.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def _write(self, devices):
        try:
            _check(devices)
        except ValueError as err:
            raise CtlError(f"Not saved to {self.file}: {err}") from None
        new = self.config_dir / f"{FILE}.new"
        write_private(new, f"{json.dumps(devices, indent=2, ensure_ascii=False)}\n")
        os.replace(new, self.file)  # never seen half written

    def _convert(self):
        """Take over the ports an earlier version kept, so that each device keeps its own. Call while locked."""
        old = self.config_dir / OLD_FILE
        if self.file.exists() or not old.exists():
            return
        try:
            ports = dict(json.loads(old.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError) as err:
            raise CtlError(f"Cannot read the ports in {old}: {err}") from None
        self._write({serial: {"serial": serial, "port": port} for serial, port in ports.items()})
        os.replace(old, old.with_name(f"{OLD_FILE}.old"))
