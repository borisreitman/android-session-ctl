"""The computer's side of the resident helper (helper/Helper.java): building it, starting and stopping it, and
asking it things. The tool does not work without it: when it cannot be used, the command fails and says why.

It has to be installed on the phone (`helper install`). Commands then start it as needed, except between
`helper stop` and `helper start`.

Timeouts are in seconds here; those inside a request to the helper are in milliseconds.
"""

import base64
import contextlib
import hashlib
import itertools
import json
import os
import re
import secrets
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import NamedTuple

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .adb import CtlError, run, sdk_roots, write_private
from .devices import Devices
from .driver import cache_directory
from .plugins import config_directory
from .recording import clear_recordings

SOURCE = Path(__file__).resolve().parent.parent / "helper" / "Helper.java"
CLASS = "com.androidsessionctl.Helper"
DIR = "/data/local/tmp/android-session-ctl"
JAR = f"{DIR}/helper.jar"
SOCKET = "localabstract:android-session-ctl-helper"
HELPER_KEY = f"{DIR}/helper.pub"  # new at each start, readable and writable by the shell user alone
UNSIGNED = 'static final String CLI_KEY = "";'  # the line of the source that takes this computer's key
PORT = 8767  # the first phone's, on this computer; the browser and Windows tools have 8765 and 8766
PORTS = 20  # how many ports that cannot be had are passed over, in finding a new phone one
PROCESS = "asc_helper"
IDLE_MINUTES = 10
SIGN_OF_LIFE = 3  # seconds between those of a command run during a recording
LEAVE_CHECKS = 50  # how often, 0.2 s apart, `stop` looks whether the helper has left, before ending it
INSTALL = "Run `android-session-ctl helper install`."

# set-text answers meaning "not this way", with nothing changed on the phone
NOT_SET = {"no-focus", "other-focus", "not-editable", "password", "unsupported"}


def expected_version(source=None):
    m = re.search(r"\bint VERSION = (\d+);", SOURCE.read_text(encoding="utf-8") if source is None else source)
    if not m:
        raise CtlError(f"No VERSION in {SOURCE}")
    return int(m[1])


def _newest(directory, has):
    """`has` under the highest-numbered folder of `directory` that contains it, or None."""

    def version(name):
        parts = re.findall(r"\d+|\D+", name.removeprefix("android-"))
        return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in parts]

    try:
        names = os.listdir(directory)
    except OSError:
        return None
    paths = (directory / name / has for name in sorted(names, key=version, reverse=True))
    return next((path for path in paths if path.exists()), None)


def build_jar(cache_dir, public_key, env=None):
    """Compile the helper, with this computer's public key in it, into a jar of dex code. Needs a JDK and the SDK."""
    env = dict(os.environ if env is None else env)
    original = SOURCE.read_text(encoding="utf-8")
    if UNSIGNED not in original:
        raise CtlError(f"{SOURCE} has no line to put the key in")
    source = original.replace(UNSIGNED, UNSIGNED.replace('""', json.dumps(public_key)))
    digest = hashlib.sha256(source.encode()).hexdigest()[:16]
    cache_dir = Path(cache_dir)
    jar = cache_dir / f"helper-{digest}.jar"
    if jar.exists():
        return jar

    roots = sdk_roots(env)
    d8 = next(filter(None, (_newest(root / "build-tools", "d8") for root in roots)), None)
    android = next(filter(None, (_newest(root / "platforms", "android.jar") for root in roots)), None)
    if not d8 or not android:
        raise CtlError("Building the helper needs the Android SDK's build tools and a platform. Set $ANDROID_HOME.")
    bundled = "/Applications/Android Studio.app/Contents/jbr/Contents/Home"
    java_home = env.get("JAVA_HOME") or (bundled if os.path.exists(bundled) else None)
    javac = os.path.join(java_home, "bin", "javac") if java_home else "javac"
    if java_home:
        env.update(JAVA_HOME=java_home, PATH=f"{os.path.join(java_home, 'bin')}{os.pathsep}{env.get('PATH', '')}")

    cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="build-", dir=cache_dir))
    try:
        options = {"env": env, "timeout": 180, "name": "building the helper"}
        copy = work / "Helper.java"
        copy.write_text(source, encoding="utf-8")
        run(javac, ["--release", "11", "-nowarn", "-classpath", str(android), "-d", str(work), str(copy)], **options)
        classes = [str(path) for path in work.joinpath(*CLASS.split(".")[:-1]).iterdir()]
        run(str(d8), ["--min-api", "26", "--lib", str(android), "--output", str(work / "helper.jar"), *classes], **options)
        os.replace(work / "helper.jar", jar)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return jar


class ComputerKey(NamedTuple):
    private_key: Ed25519PrivateKey
    public_key: str  # base64 of its DER form, as the helper takes it


def encode_public_key(key):
    der = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(der).decode()


def computer_key(directory):
    """This computer's Ed25519 key, made on first use. The private half stays in this file."""
    directory = Path(directory)
    file = directory / "helper-key.pem"
    if not file.exists():
        directory.mkdir(parents=True, exist_ok=True)
        pem = Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        try:
            handle = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass  # another command made it just now
        else:
            with os.fdopen(handle, "wb") as out:
                out.write(pem)
    private_key = serialization.load_pem_private_key(file.read_bytes(), password=None)
    return ComputerKey(private_key, encode_public_key(private_key.public_key()))


def to_sign(*parts):
    """The bytes an end of a connection signs."""
    return "\n".join(parts).encode()


class ExchangeError(Exception):
    def __init__(self, message, sent):
        super().__init__(message)
        self.sent = sent  # whether the request had gone, and so may have been acted on


def exchange(port, private_key, helper_key, request, timeout):
    """One signed request over the forwarded port. What answers has to sign with the helper's key before the
    request is sent."""
    deadline = time.monotonic() + timeout
    sent = False
    nonce = secrets.token_hex(16)
    received = b""

    def remaining():
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError
        return left

    def send(connection, message):
        connection.settimeout(remaining())
        connection.sendall(f"{json.dumps(message)}\n".encode())

    def receive(connection):
        nonlocal received
        while b"\n" not in received:
            connection.settimeout(remaining())
            chunk = connection.recv(65536)
            if not chunk:
                raise ExchangeError("the connection closed without an answer", sent)
            received += chunk
        line, _, received = received.partition(b"\n")
        return json.loads(line.decode("utf-8", "replace"))

    try:
        with socket.create_connection(("127.0.0.1", port), timeout=remaining()) as connection:
            send(connection, {"nonce": nonce})
            hello = receive(connection)
            helper = serialization.load_der_public_key(base64.b64decode(helper_key))
            theirs = str(hello["nonce"])
            try:
                helper.verify(base64.b64decode(str(hello.get("signature"))), to_sign("helper", nonce, theirs))
            except InvalidSignature:
                raise ExchangeError("what answered is not the helper", sent) from None
            body = json.dumps(request)
            signature = base64.b64encode(private_key.sign(to_sign("cli", nonce, theirs, body))).decode()
            sent = True
            send(connection, {"request": body, "signature": signature})
            return receive(connection)
    except ExchangeError:
        raise
    except TimeoutError:
        raise ExchangeError(f"no answer in {round(timeout * 1000)} ms", sent) from None
    except OSError as err:
        raise ExchangeError(str(err), sent) from None
    except Exception as err:
        raise ExchangeError(f"bad answer: {err!r}", sent) from None


class Unanswered(CtlError):
    def __init__(self, message, sent):
        super().__init__(message)
        self.sent = sent  # whether the request had gone, and so may have been acted on


class Helper:
    def __init__(self, device, cache_dir=None, config_dir=None, build=build_jar, send=exchange, warn=None, start_timeout=10):
        self.device = device
        self.config_dir = Path(config_dir) if config_dir else config_directory()
        self.devices = Devices(self.config_dir)
        self.cache_dir = Path(cache_dir) if cache_dir else cache_directory()
        self.build = build
        self.send = send
        self.warn = warn or (lambda message: print(f"warning: {message}", file=sys.stderr))
        self.start_timeout = start_timeout
        self.link = None  # (port, helper_key) once a helper has answered
        self._own_key = None
        self.ready = False  # whether it has answered, and not been given up on since

    def key(self):
        self._own_key = self._own_key or computer_key(self.config_dir)
        return self._own_key

    def request(self, link, request, timeout):
        """Send one request to the helper that `link` describes."""
        port, helper_key = link
        return self.send(port, self.key().private_key, helper_key, request, timeout)

    # ---- what this computer remembers about the device ------------------------

    def state_file(self):
        serial = re.sub(r"[^\w.-]", "_", self.device.serial, flags=re.A)
        return self.cache_dir / f"helper-{serial}.json"

    def load(self):
        try:
            return json.loads(self.state_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def save(self, **changes):
        self.cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(self.state_file(), json.dumps({**self.load(), **changes}))

    # ---- the process on the phone ----------------------------------------------

    def pid(self):
        words = self.device.shell(f"pidof {PROCESS} || true").split()
        return int(words[0]) if words and words[0].isdigit() else None

    def installed(self):
        """{"version", "key"} of the program on the phone, `key` being the computer it obeys; or None."""
        out = self.device.shell(f"[ -f {JAR} ] && CLASSPATH={JAR} app_process /system/bin {CLASS} --version || true")
        version, _, key = out.strip().partition(" ")
        return {"version": int(version), "key": key} if version.isdigit() and int(version) else None

    def kill(self):
        """End the process, answering or not, so that it lets go of UI Automation."""
        self.link = None
        self.device.shell(f"p=$(pidof {PROCESS}) && kill -9 $p; true")

    def forwards(self):
        lines = (line.split() for line in self.device.adb(["forward", "--list"]).split("\n"))
        return [dict(zip(("serial", "local", "remote"), fields)) for fields in lines if len(fields) == 3]

    def claim(self, port):
        """Have this port on this computer lead to this phone's helper, or raise CtlError if it is taken."""
        local = f"tcp:{port}"

        def held():
            return next((f for f in self.forwards() if f["local"] == local), None)

        def ours(forward):
            return bool(forward) and forward["serial"] == self.device.serial and forward["remote"] == SOCKET

        holder = held()
        if ours(holder):
            return
        if holder:
            raise CtlError(f"port {port} on this computer already forwards to {holder['remote']} on {holder['serial']}")
        try:
            self.device.adb(["forward", "--no-rebind", local, SOCKET])
        except CtlError:
            if not ours(held()):  # else another command for this phone made it just now
                raise

    def forward(self):
        """This phone's port, made to lead to its helper. Asked each time: a forward is gone after a reconnect."""
        port = self.port()
        if port is None:
            return self.assign()
        try:
            self.claim(port)
        except CtlError as err:
            raise CtlError(
                f"{err}. It is this phone's port: free it, or give the phone another with `helper start --port <number>`"
            ) from None
        return port

    # ---- which port is which phone's -------------------------------------------
    # Kept with each device (devices.py). A phone is given a port the first time and keeps it, connected or not.

    def port(self):
        """The port on this computer that is this phone's, or None if it has not been given one."""
        _, device = self.devices.find(self.device.serial)
        return device.get("port") if device else None

    def assign(self):
        """Give this phone a port that is no other phone's, and have it lead to the helper."""
        with self.devices.changing() as devices:
            name, device = self.devices.require(self.device.serial, devices)
            if "port" in device:  # another command has just done it
                self.claim(device["port"])
                return device["port"]
            taken = {other["port"] for other in devices.values() if "port" in other}
            # One that already leads to this phone's helper comes first.
            leading = [
                int(f["local"].removeprefix("tcp:"))
                for f in self.forwards()
                if f["serial"] == self.device.serial and f["remote"] == SOCKET and f["local"].startswith("tcp:")
            ]
            failures = []
            for port in itertools.chain(leading, range(PORT, 65536)):
                if port in taken:
                    continue
                try:
                    self.claim(port)
                except CtlError as err:
                    failures.append(err)
                    if len(failures) >= PORTS:
                        break
                    continue
                devices[name] = {**device, "port": port}
                return port
            raise CtlError(f"No free port for this phone from {PORT} on: {failures[-1] if failures else 'all are taken'}")

    def unforward(self, keep=None):
        for f in self.forwards():
            if f["serial"] == self.device.serial and f["remote"] == SOCKET and f["local"] != f"tcp:{keep}":
                self.device.adb(["forward", "--remove", f["local"]])

    def attach(self):
        """The running helper's answer to a ping, or None."""
        port = self.forward()

        def ping(helper_key):
            try:
                answer = self.request((port, helper_key), {"op": "ping"}, 2)
            except Exception:
                return None
            if answer.get("code") == "key":
                raise CtlError("The helper on this phone obeys another computer's key. `helper upgrade` replaces it with one for this computer.")
            if not answer.get("ok"):
                return None
            self.link = (port, helper_key)
            self.save(helperKey=helper_key)
            return answer

        helper_key = self.load().get("helperKey")
        answer = ping(helper_key) if helper_key else None
        if answer:
            return answer
        # It may have been started again since, with a new key.
        now = self.device.shell(f"cat {HELPER_KEY} 2>/dev/null || true").strip()
        return ping(now) if now and now != helper_key else None

    def poll(self, timeout):
        end = time.monotonic() + timeout
        while True:
            answer = self.attach()
            if answer or time.monotonic() >= end:
                return answer
            time.sleep(0.2)

    def spawn(self):
        # At each start, after a restart of the phone say: no video stays there for lack of a `record stop`.
        removed = clear_recordings(self.device)
        if removed:
            self.warn(f"removed from the phone, never collected: {', '.join(removed)}")
        minutes = int(self.load().get("idleMinutes") or IDLE_MINUTES)
        # Detached, so that it outlives this adb command. Only the last command may be put in the background:
        # a backgrounded `a && b` keeps adb's output open, and adb waits for it.
        self.device.shell(
            f'[ -f {JAR} ] || {{ echo "not installed" >&2; exit 1; }}; cd {DIR} || exit 1; '
            f"CLASSPATH={JAR}:/system/framework/uiautomator.jar nohup app_process /system/bin --nice-name={PROCESS} "
            f"{CLASS} {minutes} >helper.log 2>&1 </dev/null &"
        )
        self.save(helperKey=None)
        answer = self.poll(self.start_timeout)
        if answer:
            return answer
        log = self.device.shell(f"grep -m3 -E 'Exception|Error' {DIR}/helper.log 2>/dev/null || true").strip()
        self.kill()
        if "Address already in use" in log:
            raise CtlError("The helper did not start: another program on the phone holds its socket name")
        reason = f": {log}" if log else ". Is another UI Automation tool running?"
        raise CtlError(f"The helper did not start{reason}")

    def ensure(self):
        """A helper that answers, starting or restarting one as needed."""
        answer = self.attach()
        if answer:
            return answer
        if self.pid():
            answer = self.poll(3)  # another command may be starting it
            if answer:
                return answer
            self.kill()  # hung
        if not self.device.shell(f"[ -f {JAR} ] && echo yes || true").strip():
            raise CtlError(f"The helper is not installed on this phone. {INSTALL}")
        return self.spawn()

    def check_version(self, answer):
        expected = expected_version()
        version = answer["version"]
        if version != expected:
            age = "old" if version < expected else "newer than this CLI"
            force = " --force" if version > expected else ""
            self.warn(f"the helper on the phone is {age} (version {version}, expected {expected}); run `helper upgrade{force}`")

    # ---- for a recording -------------------------------------------------------

    @contextlib.contextmanager
    def kept_awake(self, every=SIGN_OF_LIFE):
        """While inside, the helper hears from this command every `every` seconds, and once more at the end, so that it
        does not take the recording for idle. This never starts a helper."""
        if not self.load().get("stopped"):
            try:
                self.attach()
            except CtlError:
                pass  # the command says so itself, if it needs the helper

        def ping():
            link = self.link  # none until a helper has answered, which may be part way through the command
            if link:
                try:
                    self.request(link, {"op": "ping"}, 2)
                except Exception:
                    pass

        done = threading.Event()

        def keep():
            while not done.wait(every):
                ping()

        thread = threading.Thread(target=keep, daemon=True)
        thread.start()
        try:
            yield
        finally:
            done.set()
            thread.join()
            ping()  # the idle time counts from here

    # ---- for the driver ------------------------------------------------------
    # Each starts the helper if need be, and raises CtlError when it cannot be used.

    def require(self):
        """Make sure there is a helper that answers, starting it if it is down."""
        if self.ready:
            return
        if self.load().get("stopped"):
            raise CtlError("The helper is stopped, and the tool does not work without it. Run `android-session-ctl helper start`.")
        self.check_version(self.ensure())
        self.ready = True

    def retire(self):
        """End a helper that cannot be used, so that it lets go of UI Automation. The next request starts another."""
        self.ready = False
        self.kill()

    def ask(self, op, params, timeout, repeatable=False):
        """One request. If the helper has gone (idle exit, a restart of the phone) or hangs, it is started again and
        asked once more. A request that had been sent is repeated only if `repeatable`, since it may have been
        acted on."""
        for attempt in (0, 1):
            self.require()
            try:
                return self.request(self.link, {**params, "op": op}, timeout)
            except Exception as err:
                sent = getattr(err, "sent", False)
                if attempt == 0 and (repeatable or not sent):
                    self.ready = False  # look again, starting it if need be
                    continue
                self.retire()
                raise Unanswered(f"The helper did not answer {op}: {err}", sent) from None

    def dump(self, quiet=500, timeout=3000):
        """{"xml", "id", "seq", "idle"}: the screen once no UI event has come for `quiet` ms."""
        why = None
        for _ in range(2):
            answer = self.ask("dump", {"quiet": quiet, "timeout": timeout}, timeout / 1000 + 5, repeatable=True)
            if answer.get("ok") and "<hierarchy" in (answer.get("xml") or ""):
                return answer
            why = answer.get("error")
        self.retire()
        raise CtlError(f"The helper could not read the screen: {why}")

    def tap(self, dump, point):
        """True if tapped; False, with nothing done, if the screen under the point is not as it was in that dump."""
        try:
            answer = self.ask("tap", {"dump": dump, "x": point[0], "y": point[1]}, 10)
        except Unanswered as err:
            if not err.sent:
                raise
            raise CtlError(f"{err}. The tap may or may not have happened; look before trying again.") from None
        if answer.get("ok"):
            return True
        if answer.get("code") in ("changed", "no-root"):
            return False
        raise CtlError(f"Tap failed: {answer.get('error')}")

    def set_text(self, field):
        """{"ok": True}, or {"ok": False, "reason"} with the field untouched."""
        try:
            answer = self.ask("set-text", field, 10)
        except Unanswered as err:
            if not err.sent:
                raise
            raise CtlError(f"{err}. The text may or may not have been set; look before trying again.") from None
        if answer.get("ok"):
            return {"ok": True}
        if answer.get("code") in NOT_SET:
            return {"ok": False, "reason": answer.get("error")}
        raise CtlError(f"Setting the text failed: {answer.get('error')}")

    def changed(self, after, timeout_ms):
        """Wait for a UI event after the one numbered `after`. None if that could not be asked."""
        try:
            answer = self.ask("changed", {"after": after, "timeout": timeout_ms}, timeout_ms / 1000 + 3, repeatable=True)
        except CtlError as err:
            self.warn(str(err))
            return None
        return answer["changed"] if answer.get("ok") else None

    # ---- the `helper` command ----------------------------------------------------

    def status(self):
        installed = self.installed()
        pid = self.pid()
        answer = None
        if pid:
            try:
                answer = self.attach()
            except CtlError:
                pass
        expected = expected_version()
        running = answer["version"] if answer else None
        installed_version = installed["version"] if installed else None
        ours = installed["key"] == self.key().public_key if installed else None
        return {
            "installed": installed is not None,
            "installedVersion": installed_version,
            "expectedVersion": expected,
            "upToDate": installed_version == expected and bool(ours) and running in (None, expected),
            **({"forThisComputer": ours} if installed else {}),
            "running": bool(answer),
            **({"notAnswering": True} if pid and not answer else {}),
            **({"pid": answer.get("pid"), "runningVersion": running, "seconds": answer.get("seconds")} if answer else {}),
            "stopped": bool(self.load().get("stopped")),
            "idleMinutes": self.load().get("idleMinutes") or IDLE_MINUTES,
            "port": self.port(),
        }

    def deploy(self):
        jar = self.build(self.cache_dir, self.key().public_key)
        self.kill()
        self.device.shell(f"mkdir -p {DIR} && chmod 700 {DIR}")
        self.device.adb(["push", str(jar), JAR], timeout=60)
        self.save(stopped=False)
        answer = self.spawn()
        self.check_version(answer)
        return answer

    def use_port(self, port=None):
        """Give this phone a chosen port. One that is another phone's, or taken, is refused."""
        if port is None or port == self.port():
            return
        if not (isinstance(port, int) and 1024 <= port <= 65535):
            raise CtlError("--port takes a number from 1024 to 65535")
        with self.devices.changing() as devices:
            name, device = self.devices.require(self.device.serial, devices)
            owner = next((other for other, kept in devices.items() if kept.get("port") == port), None)
            if owner not in (None, name):
                raise CtlError(f"port {port} is kept for the device {owner} (see {self.devices.file})")
            self.claim(port)
            self.unforward(keep=port)
            devices[name] = {**device, "port": port}

    def install(self, port=None):
        """The first copy onto a phone, or again when none answers there."""
        self.use_port(port)
        if self.pid() and self.attach():
            raise CtlError("A helper is already running. Use `helper upgrade` to replace it.")
        answer = self.deploy()
        return {"installed": answer["version"], "pid": answer.get("pid")}

    def upgrade(self, force=False):
        """Replace an older helper, or one built for another computer; with `force`, whatever is there."""
        installed = self.installed()
        if not installed:
            raise CtlError(f"The helper is not installed on this phone. {INSTALL}")
        expected = expected_version()
        version = installed["version"]
        if not force and version == expected and installed["key"] == self.key().public_key:
            return {"upgraded": False, "version": version}
        if not force and version > expected:
            raise CtlError(f"The phone has version {version}, newer than this CLI's {expected}. --force replaces it.")
        answer = self.deploy()
        return {"upgraded": True, "from": version, "version": answer["version"]}

    def start(self, idle_minutes=None, port=None):
        if idle_minutes is not None and not (isinstance(idle_minutes, int) and idle_minutes > 0):
            raise CtlError("--idle takes a whole number of minutes, at least 1")
        installed = self.installed()
        if not installed:
            raise CtlError(f"The helper is not installed on this phone. {INSTALL}")
        if installed["key"] != self.key().public_key:
            raise CtlError("The helper on this phone was built for another computer's key. Run `helper upgrade`.")
        self.use_port(port)
        restart = idle_minutes is not None
        self.save(stopped=False, **({"idleMinutes": idle_minutes} if restart else {}))
        if restart:
            self.kill()  # the limit is given at start
        answer = self.ensure()
        self.check_version(answer)
        return {"running": True, "pid": answer.get("pid"), "version": answer["version"]}

    def stop(self):
        """Stop it and leave it stopped: until `helper start`, commands neither start it nor work."""
        self.save(stopped=True)
        running = bool(self.pid())
        if running:
            try:
                attached = self.attach()
            except CtlError:
                attached = None  # a port in use must not keep it from being stopped
            if attached:
                try:
                    self.request(self.link, {"op": "stop"}, 3)
                except Exception:
                    pass  # it is ended below
                # Time to remove temporary files before it leaves.
                for _ in range(LEAVE_CHECKS):
                    if not self.pid():
                        break
                    time.sleep(0.2)
            self.kill()  # if it is still there
        self.unforward()
        self.save(helperKey=None)
        return {"stopped": running}
