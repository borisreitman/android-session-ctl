# android-session-ctl

Drive an app on a connected Android phone from the shell, over `adb`, with plugins that give a logical view of a
particular app. It is meant for testing and development, including by coding agents: instead of "tap at 360,417", a
plugin offers "greet Ada" or "open settings".

- **Nothing is added to the tested app.**
- **No server on the computer.** Each command is one process. Plugins are Python files and run on the computer.
- **JSON output.** Errors are `{"error": ...}` with a non-zero exit status.
- **Optional [resident helper](#resident-helper)** on the phone, which makes looking at the screen quicker.

## Requirements

- Python 3.10 or later, on macOS or Linux. One package, `cryptography`, goes into the repository's `.venv`. The
  `/usr/bin/python3` that comes with macOS may be too old.
- `adb`, from the Android SDK's platform tools. It is found through `$ADB`, `$ANDROID_HOME`, `$ANDROID_SDK_ROOT`, the
  usual SDK folders, then `PATH`.
- A phone or emulator with USB debugging on.
- For the resident helper only: a JDK, and the SDK's build tools and a platform.

## Setup

1. On the phone, tap **Settings → About phone → (Software information) → Build number** seven times, then turn on
   **Developer options → USB debugging**.
2. Connect it and accept the debugging prompt on the phone.
3. Install the command, from the repository:

   ```bash
   python3 -m venv .venv && .venv/bin/pip install -e .
   cp doc/android-session-ctl ~/bin/ && chmod +x ~/bin/android-session-ctl
   # then set ROOT in ~/bin/android-session-ctl to where this repository is
   ```

   The command runs from `.venv` without activating it. Without the copy in `~/bin`, use
   `.venv/bin/android-session-ctl`. After moving the repository, make `.venv` again.
4. Check:

   ```bash
   android-session-ctl devices
   android-session-ctl status
   ```

**Use a test phone.** An authorized computer can control the phone, see its screen and read the private data of debug
builds. Turn USB debugging off when you are done.

With several devices connected, name one with `-d <serial|model>`, `$ANDROID_SESSION_CTL_DEVICE` or `$ANDROID_SERIAL`.
The tool never guesses between them.

## Looking and acting

Work in a loop: **look, act, wait, look again.**

```bash
android-session-ctl launch com.example.sessionctl
android-session-ctl snapshot --text                 # elements with refs e1, e2, ...
android-session-ctl type name_input "Ada"
android-session-ctl click greet_button
android-session-ctl wait --text "Hello, Ada" --timeout 10
android-session-ctl screenshot shot.png
```

| Command | What it does |
|---|---|
| `devices` | connected devices |
| `status` | model, Android version, screen, lock, focused app, keyboard |
| `screen [package]` | activity and live fragments (quick, no screen dump) |
| `snapshot [--text]` | elements on screen, with refs |
| `find <target>`, `text` | matching elements; the visible texts |
| `click <target>` | tap an element |
| `type <target> <text> [--append] [--submit]` | replace a field's contents, or add to them; then Enter |
| `type --focused <text> [--submit]` | type into whatever has the focus |
| `press <key>...` | `back`, `home`, `enter`, `tab`, `delete`, ... or `KEYCODE_x` |
| `hide-keyboard` | close it if it is up |
| `scroll [down\|up\|left\|right] [--in <target>]` | scroll the largest scrollable area, or the one named |
| `tap <x> <y>`, `swipe <x1> <y1> <x2> <y2> [ms]` | by coordinates |
| `wait <criteria> [--gone] [--timeout s] [--interval ms]` | criteria below; exit code 124 on timeout |
| `screenshot [path]` | PNG |
| `logs [--tag T]... [--grep S\|/regex/] [--since MARK] [--package P] [--crash] [--limit N] [--text]` | logcat |
| `logs mark` | the phone's time, to pass to `--since` later |
| `app <package>` | installed version, debuggable, process id |
| `launch`, `stop`, `restart <package>` | |
| `install <apk>` | replaces the app and keeps its data; never uninstalls |
| `helper ...` | the [resident helper](#resident-helper) |
| `help` | all of the above |

**Targets.** A target is a ref from the last snapshot (`e4`), a resource id, or the exact text or content description.
`id:<id>` and `text:<text>` say which. A target that matches several elements is refused. A ref is refused as *stale*
when its element has moved or changed since the snapshot.

**Wait criteria** are repeatable, and all must hold: `--text` (part of a text, ignoring case), `--id`, `--fragment`
(resumed; quick), `--activity`. With `--gone`, none of them may hold.

`click` and `type` refuse disabled elements, and close the keyboard first when it covers the target.

## Plugins

A plugin is a file, `<name>.py`, that describes one app: its screens, its actions and what must not be pressed by
accident. Keep it in the app's own repository and tell the tool where to look.

```bash
android-session-ctl --plugin-dir sample-app/automation plugin.sample help
android-session-ctl plugin-path add /path/to/app/automation       # remember the folder
android-session-ctl plugin.sample greet Ada
android-session-ctl plugin-list
```

Folders are searched in this order: `--plugin-dir`, `$ANDROID_SESSION_CTL_PLUGINS`, then the saved path. The first
plugin of a name wins. `<name>` is lower case letters, digits and `-`; other files, such as `_shared.py`, are ignored.

### Writing one

[`sample-app/automation/sample.py`](sample-app/automation/sample.py) is a complete example. In outline:

```python
class Plugin:
    package = "com.example.app"  # required: the app's usual id
    variants = r"^com\.example\.app(\.\w+)*$"  # optional: other ids that are this app
    guards = [{"id": "erase_button", "reason": "Erases data"}]

    def __init__(self, asc):
        self.asc = asc

    def help(self):
        return {"namespace": "example", "methods": {"greet": "greet <name>"}}

    def greet(self, name):
        self.asc.type({"id": "name_input"}, name)
        self.asc.click({"id": "greet_button"})
        return self.asc.wait_for_element({"id": "greeting_text"}, timeout=10).text
```

- Every public method is a command: `say-hello` calls `say_hello`. Arguments arrive as strings, and too few or too many
  are refused. Names starting with `_` are private.
- A method returns what is to be printed: anything JSON can hold, or elements.
- A plugin runs in the tool's own Python, so any package it needs goes into `.venv`. Its folder is not on the import
  path.
- Prefer resource ids to text, and both to coordinates.

What `asc` offers:

| | |
|---|---|
| look | `screen()` (fragments, quick), `ui()` (elements: `find`, `matches`, `has`, `one`, `texts`, `contains_text`), `screenshot(path)` |
| act | `click(target)`, `type(target, text, append=, submit=)`, `press(key, ...)`, `scroll(direction, target=)`, `hide_keyboard()` |
| wait | `wait_for(fn, timeout=, interval=, what=)`, `wait(text=, id=, fragment=, activity=, gone=, timeout=)`, `wait_for_element(target, timeout=)`, `sleep(seconds)` |
| app | `info()`, `launch()`, `stop()`, `restart()` |
| inside | `log_mark()`, `logs(tags=, grep=, since=, package=, crash=, limit=)`; for debug builds `list_files(dir)`, `prefs(file, keys)`; `camera_open()` |
| other | `package`, `yes`, `permission_prompts` |

Durations are in seconds. `screen()`, `info()`, `logs()` and `prefs()` return dictionaries. A target is a string as on
the command line, `{"id": ...}`, `{"text": ...}`, or an element taken from `ui()`.

A plugin acts only on its own app. To answer a system permission prompt, say so in that call:

```python
asc.click({"id": "permission_allow_button"}, allow=asc.permission_prompts)
```

`prefs` takes the names of the keys to read and filters on the phone, so other values, which may be private keys, never
leave it.

### Another build of the app

Developers often test builds with other application ids:

```bash
android-session-ctl --app org.me.build plugin.example status    # this once
android-session-ctl plugin-package example org.me.build         # remember it
android-session-ctl plugin-package example --reset
```

### Guards

A guard names a control by `id` or `text`, optionally only while a `fragment` is showing. Pressing it is refused unless
`--yes` is given. Guards also apply to the plain `click` and `tap` commands, on the plugin's app and its variants. If a
plugin on the path cannot be loaded, taps are refused, because its guards might have forbidden them.

Guards are a protection against accidents, not a barrier: `swipe` and `press enter` do not check them.

## Resident helper

Without it, each look at the screen runs `uiautomator dump`, which starts, connects, waits for a second of quiet, dumps
and exits. The helper is a small program that stays running on the phone and keeps that connection. It is not an app,
and it knows nothing about any app.

```
without:  CLI --adb--> uiautomator: start, connect, wait, dump, exit            (every time)
with:     CLI --adb forward (port 8767)--> helper, already connected --> dump
```

It is optional. Existing plugins need no changes.

```bash
android-session-ctl helper install      # build it for this computer, copy it to the phone, start it
android-session-ctl helper status
android-session-ctl helper stop         # and leave it stopped
android-session-ctl helper start [--idle <minutes>] [--port <number>]
android-session-ctl helper upgrade [--force]
```

### How it works

The helper is one Java file, [`helper/Helper.java`](helper/Helper.java).

- **Build.** `install` and `upgrade` put this computer's public key into a copy of the source, compile it with `javac`
  and `d8`, and push the jar to `/data/local/tmp/android-session-ctl/helper.jar`.
- **Run.** `app_process` starts it as the `shell` user, under the process name `asc_helper`, detached from the `adb`
  command that started it. Its output goes to `helper.log` in the same folder.
- **UI Automation.** It connects once, as `uiautomator` does, through internal Android classes reached by reflection,
  and keeps the connection until it exits.
- **Requests.** It listens on a local socket on the phone, `android-session-ctl-helper`. Each connection carries one
  [authenticated](#authentication) request, as lines of JSON.

| Request | What the helper does |
|---|---|
| `ping` | gives its version, process id and running time |
| `dump` | waits for a quiet screen, then returns its XML. It keeps the last 8 dumps, to check taps against |
| `changed` | waits for a UI event after a given one, for at most 30 s |
| `tap` | taps a point, if what is under it is the same as in the dump named |
| `set-text` | sets the text of the focused field, if it is the one named and is editable |
| `stop` | exits |

### What changes while it runs

| | |
|---|---|
| Looking | the same XML, made by the same Android class. It waits for 500 ms without a UI event (`uiautomator`: 1 s). A screen still busy after 3 s is read anyway |
| Tapping | happens only if what is under the point is still what was checked; otherwise the tool looks again, up to three times |
| `type` | still taps the field, then sets its text directly, in any characters. `--focused`, and fields that do not accept this, use key presses (printable ASCII) |
| `wait` | on text or ids only, reads again when the screen changes |

A field that reacts only to key presses may behave differently when its text is set directly. `helper stop` returns to
key presses.

### Measured

On a Galaxy A13 (Android 13), with the sample app. These were taken with the earlier JavaScript version of the command,
before request signing was added, and have not been repeated since.

| | without | with |
|---|---|---|
| `snapshot` command | 2.4 s | 0.6 s |
| `plugin.sample greet` | 10.4 s | 3.2 s |

### Starting and stopping

- Commands use the helper after `helper install` or `helper start` on this computer, until `helper stop`.
- A command that finds it down starts it again. So does a command that loses it half way.
- A tap or a text entry that was sent but not answered is **not repeated**, since it may have happened: the command
  fails and says so.
- Copying it to the phone is always explicit (`install`, `upgrade`). A command warns when the version on the phone is
  not the expected one.

### When it exits

| When | What happens |
|---|---|
| **Idle** for 10 minutes | it disconnects from UI Automation and exits. `helper start --idle <minutes>` sets another limit, remembered for that phone |
| `helper stop` | it is asked to exit, and killed if it is still there about 3 s later. Commands do not start it again |
| `helper upgrade`, `install`, `start --idle` | any running helper is killed, and a new one started |
| It does not start, or hangs | the command kills it |
| A command cannot use it | the command says why on stderr and kills it. Looking carries on with `uiautomator`; an unanswered tap or text entry fails. After a failed start or connection, it is not tried again for a minute |
| The phone reboots | it is gone. The next command starts it |

- **Idle** means that no authenticated request is being handled, and none has been for the whole limit. Screen changes
  and refused connections do not count. The limit is checked every 5 s, or more often if it is shorter.
- When it exits by itself or on request, a disconnect that hangs does not keep it: the process is killed after 2 s.
- It exits at once, with the reason in `helper.log`, if it cannot start: for example when its socket name is taken, as
  by a helper already running, or when it cannot connect to UI Automation.

**Stop it before UI Automator tests, Appium or your own `uiautomator dump`.** Android normally allows one UI Automation
connection, and `uiautomator dump` is killed while the helper holds it. It connects without suspending accessibility
services such as TalkBack.

### Security

The helper runs as `shell`, the user `adb` commands run as. It can read the screen, tap and type: the same that
`adb shell uiautomator` and `adb shell input` already can, but it stays running. It is not root.

- The socket on the phone accepts only the `shell` and root users. Other connections are closed unanswered.
- The computer reaches it on `127.0.0.1:8767`, through `adb forward`.
- Every request must also be signed, as follows.

#### Authentication

Both ends sign with Ed25519, and no key is shared.

| Key pair | Made | Private half | Public half |
|---|---|---|---|
| computer's | on first use | `~/.config/android-session-ctl/helper-key.pem`, readable by you alone, without a passphrase | built into the helper |
| helper's | at each start | only in the helper's memory | `helper.pub` in its folder on the phone, readable by `shell` and root |

The computer reads `helper.pub` over `adb` and remembers it until it no longer matches. Each connection then goes:

1. The computer sends a new random number.
2. The helper answers with its own new random number, and signs both.
3. The computer checks that signature. Only if it is the helper's does it send the request, signed together with both
   numbers.
4. The helper checks that signature against the key it was built with. Only if it is right does it act.

- New numbers each time mean that a recorded signature cannot be used again.
- This proves who is at each end, but **encrypts nothing**. The helper's answer to the request is not signed.
- A phone's helper obeys one computer. On a second computer, `helper upgrade` rebuilds it for that one.

What an ordinary app on the phone could do, as tried with a test app on the A13:

- It cannot see the process or connect to its socket. The folder with the helper's files is open to `shell` only.
- It **can tell** that something is there: accessibility reads as enabled, and connecting is refused differently.
- It **can take the socket's name** while the helper is down. The helper then cannot start and commands fall back to
  `uiautomator`. The app receives no key, request or text.

### Limits

- Tried only on a Galaxy A13 with Android 13. Ed25519 may be missing on older versions; the helper then fails to start.
- Not tested: unplugging the cable, a reboot, turning USB debugging off, an emulator, how it reads an animating screen,
  and use alongside Appium. It did survive `adb reconnect`.
- It uses internal Android interfaces, which can change between versions.

## Limits

- A phone locked with a PIN has to be unlocked by hand.
- Physical actions, such as scanning a code, need a person.
- Screens that set `FLAG_SECURE` give black screenshots.
- Without the helper, looking can fail while the screen is animating, and `type` takes printable ASCII only.
- It is not a test framework. For repeatable tests, write Espresso or UI Automator tests.

## Settings

| Variable | Meaning |
|---|---|
| `ANDROID_SESSION_CTL_DEVICE`, `ANDROID_SERIAL` | which device |
| `ANDROID_SESSION_CTL_PLUGINS` | plugin folders, separated like `PATH` |
| `ANDROID_SESSION_CTL_CONFIG_DIR` | default `~/.config/android-session-ctl`: plugin path, application ids, the helper key |
| `ANDROID_SESSION_CTL_CACHE_DIR` | default `~/.cache/android-session-ctl`: snapshot refs, helper builds and state |
| `ANDROID_SESSION_CTL_DEBUG` | print stack traces |
| `ADB`, `ANDROID_HOME`, `ANDROID_SDK_ROOT` | where `adb` and the SDK are |
| `JAVA_HOME` | for building the helper; default Android Studio's on macOS, else `javac` on `PATH` |

To remove the helper from a phone:

```bash
android-session-ctl helper stop
adb shell rm -r /data/local/tmp/android-session-ctl
```

## Development

```bash
.venv/bin/python -m unittest discover -s tests -t .      # no phone needed
sample-app/tools/build.sh           # the sample app
android-session-ctl install sample-app/app/build/outputs/apk/debug/app-debug.apk
android-session-ctl --plugin-dir sample-app/automation plugin.sample greet Ada
```

| Path | Contents |
|---|---|
| `android_session_ctl/` | the command (`cli.py`), device actions (`driver.py`), `adb`, screen parsing, plugins, the helper's client |
| `helper/Helper.java` | the program on the phone. Raise `VERSION` when you change it |
| `sample-app/` | a small app and its plugin |
| `tests/` | tests with stand-ins for the phone |
