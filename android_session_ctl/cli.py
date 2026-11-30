"""android-session-ctl: drive an app on a connected Android phone, over adb.

CLI --adb--> phone            app plugins (<name>.py) run here, on the computer
"""

import json
import math
import os
import sys
import time
import traceback
from datetime import datetime

from .adb import CtlError, Device, connect, find_adb, list_devices
from .devices import Devices
from .driver import Driver
from .helper import Helper
from .plugins import Plugins, add_plugin_dir, load_config, remove_plugin_dir, set_plugin_package
from .recording import Journal, Recording
from .ui import Element, describe_element

USAGE = """Drive an app on a connected Android phone or emulator, from the shell.

  android-session-ctl devices                     connected devices, with their nicknames
  android-session-ctl register-device <nickname> [<serial>] [--port <number>]
        required once for each device, before any command can use it. Without a serial: the one device
        connected. For a device registered already, this renames it, or changes its port.
  android-session-ctl registered-devices          every device registered, and whether it is connected
  android-session-ctl status                      model, Android version, screen, lock, focused app
  android-session-ctl screen [package]            activity and live fragments (quick)
  android-session-ctl snapshot [--text]           elements on screen with refs e1, e2, ... (about 2 s)
  android-session-ctl find <target>               matching elements
  android-session-ctl text                        the visible texts
  android-session-ctl click <target>
  android-session-ctl type <target> <text> [--append] [--submit]
  android-session-ctl type --focused <text> [--submit]
  android-session-ctl press <key>...              back, home, enter, tab, delete, ... or KEYCODE_x
  android-session-ctl hide-keyboard               close it if it is up (click and type do this when it is in the way)
  android-session-ctl scroll [down|up|left|right] [--in <target>]
  android-session-ctl tap <x> <y>
  android-session-ctl swipe <x1> <y1> <x2> <y2> [ms]
  android-session-ctl wait <criteria> [--gone] [--timeout s] [--interval ms]
        criteria (repeatable, all must hold): --text S (part of a text), --id ID,
        --fragment Name (resumed, quick), --activity Name. Exit code 124 on timeout.
  android-session-ctl screenshot [path]
  android-session-ctl record start [--session <id>] [--dir <folder>] [--time-limit <seconds>]
        [--idle-timeout <seconds>]
  android-session-ctl record stop | status
        a video of one phone's screen, and a JSON Lines file of the commands run on that phone meanwhile,
        each with what it printed (so `text` or `snapshot` records what was on the screen).
        Both are named <session id>-<nickname>-<time>, in the folder given or this one. The ID is --session,
        else $ANDROID_SESSION_CTL_SESSION, else a new one. At most 180 s. The helper stops it after 10 s
        without a command (--idle-timeout, from 5). A phone holds at most one video:
        `start`, and each start of the helper, removes any that was never collected.
  android-session-ctl recording-annotation <text>
        add a note to the history of the recording open on the phone, such as "Now, fill in the name", for
        whoever reads it. It does nothing else.
  android-session-ctl logs [--tag T]... [--grep S|/regex/] [--since MARK] [--package P] [--crash] [--limit N] [--text]
  android-session-ctl logs mark                   the device time, to pass to --since later
  android-session-ctl app <package>               installed version, debuggable, process id
  android-session-ctl launch | stop | restart <package>
  android-session-ctl install <apk>               replaces the app and keeps its data
  android-session-ctl add-picture <file> <subpath> [--ahead <seconds>]
  android-session-ctl remove-pictures <subpath>
        put <file>, a picture on this computer, into the phone's gallery, as <subpath> (folders and file name)
        inside Pictures/android-session-ctl, or delete one there, or a folder of them. They are temporary: the helper
        removes them when it starts and when it exits.
  android-session-ctl add-file <file> <subpath>
  android-session-ctl remove-files <subpath>
        the same for any file, such as a PDF: it goes inside Documents/android-session-ctl, where the phone's file
        picker finds it, and is temporary too. Its name gets a random ending (report-3f9a2c1d.pdf), so that no other
        file has it; the answer says which, and remove-files takes that name.
  android-session-ctl helper status | install | upgrade [--force] | start [--idle <minutes>] | stop
        a program that stays on the phone and looks at the screen, taps and sets text. Required: run
        `helper install` once for each phone. Commands start it if it is down (it exits after 10 idle
        minutes). Stop it before UI Automator tests or Appium; until `helper start`, commands then fail.
        Each phone has a port of its own here, from 8767 on, kept for it; `install` and `start` take
        --port <number> to choose.
  android-session-ctl plugin.<name> [method] [args...]
  android-session-ctl plugin-list
  android-session-ctl plugin-path [list | add <dir> | remove <dir>]
  android-session-ctl plugin-package <name> [<application id> | --reset]
        show or save which build of its app a plugin drives (a developer's own id, say)

Devices are defined like ssh hosts, in ~/.config/android-session-ctl/devices.json:
  {"s22": {"serial": "R5CTA01114F", "port": 8767}}
A device that is not there is refused; add it with register-device.

<target>  a ref from the last snapshot (e4), or a resource id, or the exact text or content
          description. id:<id> and text:<text> say which. Several matches are refused.

Options, anywhere before a "--":
  -d, --device <name>           which device, when several are connected: its nickname, serial or
                                model (also $ANDROID_SESSION_CTL_DEVICE, $ANDROID_SERIAL)
  --plugin-dir <dir>            look for plugins here first (repeatable;
                                also $ANDROID_SESSION_CTL_PLUGINS)
  --app <application id>        run a plugin against this build of its app, this once
  --yes                         do what a plugin guards (erase data, buy, link a device, ...)

Commands that look at or touch the screen fail at once if the phone is locked or its screen is off.
`status` says which; `press wake` turns the screen on.

Output is JSON on stdout; errors are {"error": ...} with a non-zero exit status."""


def _encode(value):
    if isinstance(value, Element):
        return describe_element(value)
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"{type(value).__name__} cannot be printed as JSON")


def out(value):
    print(json.dumps(value, indent=2, ensure_ascii=False, default=_encode))


def lines(items):
    for line in items:
        print(line)


def _as_printed(value):
    """The value as its JSON holds it, elements and all."""
    return json.loads(json.dumps(value, ensure_ascii=False, default=_encode))


def parse_global(argv):
    """Take the options every command shares; the rest is the command's own."""
    options = {"device": None, "app": None, "plugin_dirs": [], "yes": False}
    rest = []
    args = iter(argv)
    for arg in args:
        if arg == "--":
            rest.extend(args)
        elif arg == "--yes":
            options["yes"] = True
        elif arg in ("-d", "--device", "--plugin-dir", "--app"):
            value = next(args, None)
            if not value:
                raise CtlError(f"{arg} needs a value")
            if arg == "--plugin-dir":
                options["plugin_dirs"].append(value)
            else:
                options["app" if arg == "--app" else "device"] = value
        else:
            rest.append(arg)
    return options, rest


def parse_options(args, spec, command):
    """Parse a command's own options. spec: {"--name": "flag" | "value" | "list"}"""
    options = {}
    positional = []
    rest = iter(args)
    for arg in rest:
        kind = spec.get(arg)
        if not kind:
            if arg.startswith("--"):
                raise CtlError(f"{command}: unknown option {arg}")
            positional.append(arg)
            continue
        key = arg[2:]
        if kind == "flag":
            options[key] = True
            continue
        value = next(rest, None)
        if value is None:
            raise CtlError(f"{command}: {arg} needs a value")
        if kind == "list":
            options.setdefault(key, []).append(value)
        else:
            options[key] = value
    return options, positional


def _number(value, name, fallback=None):
    if value is None:
        return fallback
    try:
        n = float(value)
    except ValueError:
        n = math.nan
    if not math.isfinite(n) or n < 0:
        raise CtlError(f"--{name} takes a non-negative number, got '{value}'")
    return int(n) if n.is_integer() else n


def _required(value, usage):
    if not value:
        raise CtlError(f"usage: {usage}")
    return value


def _first(args):
    return args[0] if args else None


def register_device(args):
    usage = "register-device <nickname> [<serial>] [--port <number>]"
    options, positional = parse_options(args, {"--port": "value"}, "register-device")
    if len(positional) not in (1, 2):
        raise CtlError(f"usage: {usage}")
    listed = list_devices()
    if len(positional) == 2:
        serial = positional[1]
    elif len(listed) == 1:
        serial = listed[0]["serial"]
    else:
        found = ", ".join(d["serial"] for d in listed) or "(none)"
        raise CtlError(f"usage: {usage}. The serial can be left out only when one device is connected. Connected: {found}")
    connected = any(d["serial"] == serial and d["state"] == "device" for d in listed)
    helper = Helper(Device(find_adb(), serial)) if connected else None
    port = _number(options.get("port"), "port")
    nickname = positional[0]
    before, device = Devices().register(nickname, serial, port=port, claim=helper.claim if helper else None)
    warning = None
    if helper:
        try:
            if port is None:
                device = {**device, "port": helper.forward()}
            else:
                helper.unforward(keep=port)
        except CtlError as err:  # registered all the same
            warning = str(err)
    return {
        "registered": nickname,
        **device,
        "connected": connected,
        **({"renamedFrom": before} if before and before != nickname else {}),
        **({"warning": warning} if warning else {}),
    }


def registered_devices():
    """Every device defined, connected or not."""
    connected = {d["serial"]: d for d in list_devices()}
    rows = []
    for name, device in Devices().load().items():
        found = connected.get(device["serial"])
        now = {"connected": bool(found) and found["state"] == "device"}
        if found:
            now.update(state=found["state"], model=found["model"])
        rows.append({"nickname": name, **device, **now})
    return rows


def _run(argv, journal):
    # What a command on a phone prints also goes to the journal.
    def show(value):
        journal.output = _as_printed(value)
        out(value)

    def show_lines(items):
        journal.output = list(items)
        lines(journal.output)

    options_for_all, rest = parse_global(argv)
    command = _first(rest)
    args = rest[1:]
    if command in (None, "", "help", "--help", "-h"):
        print(USAGE)
        return 0 if command else 1
    app = options_for_all["app"]
    plugin_dirs = options_for_all["plugin_dirs"]
    if app is not None and not command.startswith("plugin.") and command != "plugin-package":
        raise CtlError("--app applies to plugin commands; other commands take the package as an argument")
    plugins = Plugins(flag_dirs=plugin_dirs, app=app)

    # Commands that need no device.
    if command == "devices":
        listed = list_devices()
        names = {serial: name for name, serial in Devices().nicknames().items()}
        return out([{"nickname": names.get(d["serial"]), **d} for d in listed])
    if command == "register-device":
        if options_for_all["device"]:
            raise CtlError("register-device takes the serial as an argument, not --device")
        return out(register_device(args))
    if command == "registered-devices":
        if args:
            raise CtlError("usage: registered-devices")
        return out(registered_devices())
    if command == "plugin-list":
        return out({"path": plugins.dirs, "plugins": plugins.found()})
    if command == "plugin-package":
        usage = "plugin-package <name> [<application id> | --reset]"
        name = _required(_first(args), usage)
        if len(args) > 2 or app:
            raise CtlError(f"usage: {usage}")
        plugins.load(name)  # refuse a name that is no plugin
        if len(args) == 2:
            set_plugin_package(name, None if args[1] == "--reset" else args[1])
        return out(Plugins(flag_dirs=plugin_dirs).package_for(name))
    if command == "plugin-path":
        action = args[0] if args else "list"
        directory = args[1] if len(args) > 1 else None
        if action == "list":
            return out(load_config()["pluginDirs"])
        if action == "add":
            return out(add_plugin_dir(_required(directory, "plugin-path add <dir>")))
        if action == "remove":
            return out(remove_plugin_dir(_required(directory, "plugin-path remove <dir>")))
        raise CtlError("usage: plugin-path [list | add <dir> | remove <dir>]")

    is_plugin = command.startswith("plugin.")
    namespace = command.removeprefix("plugin.")
    # A plugin's help needs no phone.
    if is_plugin and (not args or args[0] == "help"):
        return out(plugins.invoke(namespace, ["help"], None))

    def connected():
        registry = Devices()
        device = connect(wanted=options_for_all["device"], nicknames=registry.nicknames())
        registry.require(device.serial)  # no device is used without its definition
        d = Driver(device, Helper(device), yes=options_for_all["yes"], guards_for=plugins.guards_for)
        if command not in ("record", "recording-annotation"):  # they write to the history themselves
            journal.watch(d)
        return d

    def driver():
        d = connected()
        d.helper.require()  # no command drives a phone without it
        return d

    if is_plugin:
        plugins.load(namespace)  # report a missing plugin before looking for a device
        journal.hide(args[1:], needs_success=True)
        return show(plugins.invoke(namespace, args, driver()))

    if command == "status":
        return show(driver().status())
    if command == "helper":
        usage = "helper status | install [--port n] | upgrade [--force] | start [--idle <minutes>] [--port n] | stop"
        action = args[0] if args else "status"
        spec = {"install": {"--port": "value"}, "upgrade": {"--force": "flag"}, "start": {"--idle": "value", "--port": "value"}}
        if action not in ("status", "install", "upgrade", "start", "stop"):
            raise CtlError(f"usage: {usage}")
        options, positional = parse_options(args[1:], spec.get(action, {}), f"helper {action}")
        if positional:
            raise CtlError(f"usage: {usage}")
        values = {
            "port": _number(options.get("port"), "port"),
            "idle_minutes": _number(options.get("idle"), "idle"),
            "force": options.get("force", False),
        }
        takes = {"install": ["port"], "upgrade": ["force"], "start": ["idle_minutes", "port"]}
        helper = connected().helper
        return show(getattr(helper, action)(**{name: values[name] for name in takes.get(action, [])}))
    if command == "record":
        usage = "record start [--session <id>] [--dir <folder>] [--time-limit <s>] [--idle-timeout <s>] | stop | status"
        action = _first(args)
        if action not in ("start", "stop", "status"):
            raise CtlError(f"usage: {usage}")
        start_spec = {"--session": "value", "--dir": "value", "--time-limit": "value", "--idle-timeout": "value"}
        spec = start_spec if action == "start" else {}
        options, positional = parse_options(args[1:], spec, f"record {action}")
        if positional:
            raise CtlError(f"usage: {usage}")
        if action == "status":  # looking does not keep a recording from being idle
            d = connected()
            return show(Recording(d.device, d.cache_dir).status())
        if action == "stop":  # a recording can be collected from a locked phone
            d = connected()
            with d.helper.kept_awake():  # so that the helper does not stop it too, meanwhile
                return show(Recording(d.device, d.cache_dir).stop())
        given = {"time_limit": "time-limit", "idle_timeout": "idle-timeout"}
        chosen = {name: _number(options[flag], flag) for name, flag in given.items() if flag in options}
        d = driver()
        d.require_unlocked()
        recording = Recording(d.device, d.cache_dir)
        nickname, _ = Devices().require(d.device.serial)
        with d.helper.kept_awake():  # the idle time counts from when it has started
            return show(recording.start(nickname, session=options.get("session"), directory=options.get("dir"), **chosen))
    if command == "recording-annotation":
        text = _required(" ".join(args), "recording-annotation <text>")
        d = connected()  # a note needs neither a working helper nor an unlocked phone
        with d.helper.kept_awake():
            return show(Recording(d.device, d.cache_dir).annotate(text, issued=journal.began))
    if command == "screen":
        return show(driver().screen(_first(args)))
    if command == "snapshot":
        options, _ = parse_options(args, {"--text": "flag"}, command)
        ui = driver().snapshot()
        if not options.get("text"):
            return show(ui.elements)
        rows = []
        for e in ui.elements:
            d = describe_element(e)
            label = json.dumps(e.text or e.desc, ensure_ascii=False)
            flags = ",".join(d.get("flags", []))
            if e.hint:
                label += f" hint={json.dumps(e.hint, ensure_ascii=False)}"
            rows.append(f"{d['ref']:<4} {e.id or '-':<28} {e.class_name:<18} {label} {flags}".rstrip())
        return show_lines(rows)
    if command == "find":
        target = _required(" ".join(args), "find <target>")
        return show(driver().snapshot().matches(target))
    if command == "text":
        return show(driver().ui().texts())
    if command == "click":
        target = _required(" ".join(args), "click <target>")
        return show(driver().click(target))
    if command == "type":
        options, positional = parse_options(args, {"--append": "flag", "--submit": "flag", "--focused": "flag"}, command)
        target = None
        if not options.pop("focused", False):
            target = _required(positional.pop(0) if positional else None, "type <target> <text>  |  type --focused <text>")
        if not positional:
            raise CtlError('type: no text given (pass "" to clear a field)')
        journal.hide(positional)
        return show(driver().type(target, " ".join(positional), **options))
    if command == "press":
        return show(driver().press(*args))
    if command == "hide-keyboard":
        return show(driver().hide_keyboard())
    if command == "tap":
        x, y = (args + [None, None])[:2]
        return show(driver().tap(x, y))
    if command == "swipe":
        return show(driver().swipe(*args[:5]))
    if command == "scroll":
        options, positional = parse_options(args, {"--in": "value"}, command)
        return show(driver().scroll(positional[0] if positional else "down", target=options.get("in")))
    if command == "wait":
        spec = {
            "--text": "list", "--id": "list", "--fragment": "list", "--activity": "list",
            "--gone": "flag", "--timeout": "value", "--interval": "value",
        }  # fmt: skip
        options, positional = parse_options(args, spec, command)
        if positional:
            raise CtlError(f"wait: unexpected argument '{positional[0]}' (use --text, --id, --fragment or --activity)")
        options["timeout"] = _number(options.get("timeout"), "timeout", 30)
        options["interval"] = _number(options.get("interval"), "interval", 300) / 1000
        return show(driver().wait(**options))
    if command == "screenshot":
        return show(driver().screenshot(_first(args)))
    if command == "logs":
        if _first(args) == "mark":
            return show({"mark": driver().log_mark()})
        spec = {
            "--tag": "list", "--grep": "value", "--since": "value", "--package": "value",
            "--crash": "flag", "--limit": "value", "--text": "flag", "--wait": "value",
        }  # fmt: skip
        options, positional = parse_options(args, spec, command)
        if positional:
            raise CtlError(f"logs: unexpected argument '{positional[0]}'")
        limit = _number(options.get("limit"), "limit", 500)
        wait = _number(options.get("wait"), "wait", 0)
        d = driver()
        if wait:
            time.sleep(wait / 1000)
        result = d.logs(
            tags=options.get("tag"),
            grep=options.get("grep"),
            since=options.get("since"),
            package=options.get("package"),
            crash=options.get("crash", False),
            limit=limit,
        )
        return show_lines(result["lines"]) if options.get("text") else show(result)
    if command == "app":
        package = _required(_first(args), "app <package>")
        return show(driver().app_info(package))
    if command in ("launch", "stop"):
        package = _required(_first(args), f"{command} <package>")
        return show(getattr(driver(), command)(package))
    if command == "restart":
        package = _required(_first(args), "restart <package>")
        return show(driver().restart(package))
    if command == "install":
        apk = _required(_first(args), "install <apk>")
        return show(driver().install(apk))
    if command == "add-picture":
        usage = "add-picture <file> <subpath> [--ahead <seconds>]"
        options, positional = parse_options(args, {"--ahead": "value"}, command)
        if len(positional) != 2:
            raise CtlError(f"usage: {usage}")
        ahead = _number(options.get("ahead"), "ahead", 0)
        return show(driver().add_picture(*positional, ahead=ahead))
    if command == "remove-pictures":
        if len(args) != 1:
            raise CtlError("usage: remove-pictures <subpath>")
        return show(driver().remove_pictures(args[0]))
    if command == "add-file":
        if len(args) != 2:
            raise CtlError("usage: add-file <file> <subpath>")
        return show(driver().add_file(*args))
    if command == "remove-files":
        if len(args) != 1:
            raise CtlError("usage: remove-files <subpath>")
        return show(driver().remove_files(args[0]))
    raise CtlError(f"Unknown command: {command} (see: android-session-ctl help)")


def _message(err):
    # A plain error says what it means; for others, such as KeyError, the kind is half of it.
    if isinstance(err, CtlError) or type(err) in (Exception, ValueError, RuntimeError):
        return str(err)
    return f"{type(err).__name__}: {err}"


def main(argv=None):
    """Run one command and return its exit status."""
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # whatever the locale says
    argv = sys.argv[1:] if argv is None else argv
    journal = Journal(argv)
    code, error = 1, None
    try:
        try:
            code = _run(argv, journal) or 0
        except BrokenPipeError:
            raise
        except Exception as err:
            error = _message(err)
            code = err.exit_code if isinstance(err, CtlError) else 1
            out({"error": error})
            if os.environ.get("ANDROID_SESSION_CTL_DEBUG"):
                traceback.print_exc()
        sys.stdout.flush()
    except BrokenPipeError:  # the reader, such as `head`, has gone
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        code = 1
    except KeyboardInterrupt:
        code, error = 130, "interrupted"
    journal.finish(code, error)
    return code
