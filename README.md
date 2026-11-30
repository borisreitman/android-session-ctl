# android-session-ctl

Drive an app on a connected Android phone from the shell, over `adb`, with plugins that give a logical view of a
particular app. It is meant for testing and development, including by coding agents: instead of "tap at 360,417", a
plugin offers "greet Ada" or "open settings".

- **Nothing is added to the tested app.**
- **No server on the computer.** Each command is one process. Plugins are Python files and run on the computer.
- **JSON output.** Errors are `{"error": ...}` with a non-zero exit status.
- **A [resident helper](#resident-helper)** on the phone looks at the screen, taps and sets text, and removes
  [temporary files](#temporary-files). The tool does not work without it.

## License

This project is **[GNU GPL v3](LICENSE) or later**.

It can read whatever is on your phone's screen, tap and type. The GPL keeps distributed changes open, so you can always
inspect the code that drives your phone. The resident helper is built on your computer from its source,
[`helper/Helper.java`](helper/Helper.java).

## Requirements

- Python 3.10 or later, on macOS or Linux. One package, `cryptography`, goes into the repository's `.venv`. The
  `/usr/bin/python3` that comes with macOS may be too old.
- `adb`, from the Android SDK's platform tools. It is found through `$ADB`, `$ANDROID_HOME`, `$ANDROID_SDK_ROOT`, the
  usual SDK folders, then `PATH`.
- A phone or emulator with USB debugging on.
- A JDK, and the SDK's build tools and a platform, to build the helper.
- Ed25519 on the phone, for the helper. Tried on Android 13; older versions may lack it, and then the tool does not
  work.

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
4. [Register](#devices) the phone, put the [resident helper](#resident-helper) on it, and check:

   ```bash
   android-session-ctl devices
   android-session-ctl register-device s22 R5CTA01114F    # once: your nickname, the serial `devices` shows
   android-session-ctl helper install     # once for each phone
   android-session-ctl status
   ```

**Use a test phone.** An authorized computer can control the phone, see its screen and read the private data of debug
builds. Turn USB debugging off when you are done.

With several devices connected, name one with `-d <nickname|serial|model>`, `$ANDROID_SESSION_CTL_DEVICE` or
`$ANDROID_SERIAL`. The tool never guesses between them.

## Devices

**A device has to be registered before it can be used.** Registering gives it a nickname and its properties, much like
a host in `~/.ssh/config`. They are kept in `~/.config/android-session-ctl/devices.json`:

```json
{
  "s22": {
    "serial": "R5CTA01114F",
    "port": 8767
  },
  "a13": {
    "serial": "R5CTB1SXKRP",
    "port": 8768
  }
}
```

```bash
android-session-ctl register-device s22 R5CTA01114F
android-session-ctl -d s22 status
android-session-ctl devices                 # connected devices; "nickname": null is not registered
android-session-ctl registered-devices      # registered devices, connected or not
```

`register-device <nickname> [<serial>] [--port <number>]`

| | |
|---|---|
| Serial left out | the one device connected; refused if there are several, or none |
| Port | filled in at once if the device is connected, else at its first use. `--port` chooses it |
| Registered already | the same command renames it, or changes its port; its other properties stay |
| Refused | a nickname or port that is another device's |
| Not connected | it can still be registered, with its serial; the answer says `"connected": false` |

Every other command that connects to a device fails for one that is not registered, `helper install` included.
`devices`, `registered-devices`, `help`, the `plugin-...` commands and a plugin's `help` need no registration.

| Property | Meaning |
|---|---|
| `serial` | required: the serial number `adb devices` shows |
| `port` | the [port](#ports) on this computer that leads to the device's helper |

- **By hand.** The file can be edited instead: an entry needs only its `serial`.
- **A nickname comes first.** It is matched exactly, before serial numbers and models, and means that device alone: if
  it is not connected, the command fails.
- **Rules.** A serial and a port each belong to one device, and a nickname cannot be another device's serial. A file
  that breaks them, or is not valid JSON, stops every command that needs a device. Other properties are left as they are.
- A device connected over Wi-Fi shows another serial number, so it is another entry.
- The file moves with `$ANDROID_SESSION_CTL_CONFIG_DIR`. An older `helper-ports.json` there is converted on first use
  and renamed to `helper-ports.json.old`; its devices are registered under their serial numbers, until renamed.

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
| `devices`, `registered-devices` | connected devices; [registered](#devices) ones |
| `register-device <nickname> [<serial>]` | define a device, which every other command needs |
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
| `record start`, `stop`, `status` | a [video of the screen](#recording), with the commands run meanwhile |
| `recording-annotation <text>` | a [note](#annotations) in the open recording's history |
| `logs [--tag T]... [--grep S\|/regex/] [--since MARK] [--package P] [--crash] [--limit N] [--text]` | logcat |
| `logs mark` | the phone's time, to pass to `--since` later |
| `app <package>` | installed version, debuggable, process id |
| `launch`, `stop`, `restart <package>` | |
| `install <apk>` | replaces the app and keeps its data; never uninstalls |
| `add-picture <file> <subpath> [--ahead s]`, `remove-pictures <subpath>` | [pictures](#pictures) in the phone's gallery |
| `add-file <file> <subpath>`, `remove-files <subpath>` | [files](#files), such as PDFs, for the phone's file picker |
| `helper ...` | the [resident helper](#resident-helper) |
| `help` | all of the above |

**Targets.** A target is a ref from the last snapshot (`e4`), a resource id, or the exact text, content description or
placeholder.
`id:<id>` and `text:<text>` say which. A target that matches several elements is refused. A ref is refused as *stale*
when its element has moved or changed since the snapshot.

**Placeholders.** An empty field that shows a hint has no `text`; the hint is given apart, as `hint` (in
`snapshot --text`, `"" hint="Your name"`). `text` does not list it. A target, a guard's `text` and `wait --text` still
match it, since it is on the screen.

**Wait criteria** are repeatable, and all must hold: `--text` (part of a text, ignoring case), `--id`, `--fragment`
(resumed; quick), `--activity`. With `--gone`, none of them may hold.

`click` and `type` refuse disabled elements, and close the keyboard first when it covers the target.

**A locked phone is an error.** Commands that look at or touch the screen, and plugin methods that do, fail at once if
the phone is locked or its screen is off, also part way through a `wait`. `status` says which. `press wake` and
`press sleep` always work, as do `logs`, `app`, `install` and `stop`.

**An app that does not answer** Android's request for its fragments is an error while it is in front: `screen` fails,
and `wait --fragment` keeps trying until it times out, then says why. For an app that is not in front, `screen <package>`
lists no fragments and gives the reason in `dumpFailed`. A tap that a guard limits to a fragment is refused if the
fragments cannot be read.

### Pictures

To test an app that takes a picture from the gallery:

```bash
android-session-ctl add-picture photo.png trip/beach.png       # {"path": ..., "date": ...}
android-session-ctl remove-pictures trip/beach.png             # that picture
android-session-ctl remove-pictures trip                       # or the folder, with all in it
```

As with `cp`, the source comes first: `<file>` is the picture on this computer.
**`<subpath>` is where it goes inside `Pictures/android-session-ctl`** in the main user's storage: a file name,
with any folders before it. All pictures this tool adds are under that one folder.

- `add-picture` copies one picture file from this computer there, replacing one of the same path, and has the gallery
  list it. The file on this computer may have any name.
- Each name in the subpath may hold letters, digits, `.`, `_` and `-`, and not start with a `.`, so a path cannot lead
  out of the folder. It ends with the file name, such as `beach.png`.
- The picture is dated by the phone's clock, `--ahead` seconds later, and `date` is that, in the phone's time zone. A
  picture that records its own date, as camera photos do, is shown with that one.
- `remove-pictures` deletes that picture or folder, and then any folder this leaves empty. Nothing outside
  `Pictures/android-session-ctl` is touched.
- **The pictures are [temporary](#temporary-files).** The helper removes them when it starts and when it exits, after 10
  idle minutes for example.
- Neither command needs the phone unlocked.

Plugins have `asc.add_picture(file)` and `asc.remove_pictures()`. Their subpath is always the application id and the
file's name, such as `com.example.app/photo.png`, and removal is of that application id's folder.

### Files

To test an app that attaches or opens a file, such as a PDF:

```bash
android-session-ctl add-file report.pdf trip/report.pdf        # {"path": ..., "name": "report-3f9a2c1d.pdf"}
android-session-ctl remove-files trip/report-3f9a2c1d.pdf      # that file
android-session-ctl remove-files trip                          # or the folder, with all in it
```

These work as the [picture commands](#pictures) do, except that:

- **`<subpath>` is where the file goes inside `Documents/android-session-ctl`** in the main user's storage, where the
  system file picker finds it. A file of any type may be added.
- **The name gets a random ending,** before the extension, so that no other file on the phone has it and a search for it
  finds this file alone. Take the name from the answer. Adding the same file again makes another copy.
- The file is dated by the phone's clock, as it is now, so the picker lists it among the recent ones. There is no
  `--ahead`: the picker shows a file by its name.
- The same names are allowed, so give a file with spaces in its name a subpath without them.
- **They are [temporary](#temporary-files) too,** and neither command needs the phone unlocked.

Plugins have `asc.add_file(file)` and `asc.remove_files()`, for a folder named after the application id.

## Recording

A recording is a video of one phone's screen, together with the history of the commands run on that phone while it was
being made.

```bash
android-session-ctl record start --dir recordings
android-session-ctl recording-annotation "Test greeting someone by name"
android-session-ctl --plugin-dir sample-app/automation plugin.sample greet Ada
android-session-ctl record status
android-session-ctl record stop
```

Each phone has its own pair of files, linked by their name, which begins with the session ID:

```
recordings/<session id>-<nickname>-<YYYYmmdd-HHMMSS>.mp4               the video, there after `stop`
recordings/<session id>-<nickname>-<YYYYmmdd-HHMMSS>.commands.jsonl    that phone's commands, written as they finish
```

`<nickname>` is the device's, from [`devices.json`](#devices), as it was at `start`; characters other than letters,
digits, `.`, `_` and `-` become `_`.

**The session ID** links a recording to the work it shows. It is the first of: `--session <id>`,
`$ANDROID_SESSION_CTL_SESSION`, or eight new random characters. Give several phones the same ID to group their
recordings.

**The history** has one JSON object on each line: a `start` line, which names the device and the video, a `command`
line for each command, an [`annotation`](#annotations) line for each note, and a `stop` line.

```json
{"event": "command", "at": 2.4, "time": "2026-11-29T15:30:02.400-06:00", "argv": ["-d", "a13", "text"], "exit": 0, "seconds": 0.8, "output": ["Sample Home", "Ada", "GREET", "Hello, Ada!"]}
```

`at` is when the command began, in seconds from the start of the recording, by this computer's clock: roughly where to
look in the video. A failed command also has its `error`.

`output` is what the command printed: the JSON value, or for `snapshot --text` and `logs --text` a list of lines. So
**to keep what was on the screen, look at it** during the recording, with `text`, `snapshot`, `screen`, or a plugin
method that reads it. Nothing is read from the screen unless a command asks, and a plugin command has only what its
method returns.

| | |
|---|---|
| Which commands | those of `android-session-ctl` that connect to this phone, failed ones too, except `record` itself and [`recording-annotation`](#annotations). A plugin command is one line, with none for the steps inside it. Plain `adb` commands and touches by hand are not listed |
| Length | at most 180 seconds (`--time-limit` for less). Later commands are not listed. `stop` is still needed to collect the video |
| Where | `--dir`, else the current folder. `stop` writes there, whichever folder it is run from |
| One at a time | one recording for each phone, open from `start` until `stop`. Several phones can record at once |
| Idle | the [helper](#resident-helper) stops the recording after 10 s without a command (`--idle-timeout`, from 5 to 180). A command counts for as long as it runs, and so does a note; `record status` and plain `adb` do not. `stop` then reports `"ended": "idle"`, and later commands are not listed |
| Space on the phone | at most one video. `stop` removes it once copied. `start` first removes any left there, listed as `removedFromPhone`, even one another computer has yet to collect; it fails while one is still being recorded. A start of the [helper](#resident-helper), as after a restart of the phone or its idle exit, removes them too, with a warning |
| Locked phone | `start` fails; `stop`, `status` and `recording-annotation` work |
| If the copy fails | the video stays on the phone, and `record stop` can be run again, until it is removed to save space (below) |

**Redaction.** In the history, what `type` was given reads `(redacted)` unless the field was seen not to be a password
field, so `type --focused` is always redacted. A plugin method's arguments are redacted if it fails, or types into a
password field. The error and the output of a command with redacted text are redacted too. Text given any other way is
not covered, such as a PIN that a plugin enters by tapping digits. **Outputs are otherwise kept as printed**: screen
texts, log lines, whatever a plugin returns. Password fields read `(password)` in screen output, as always. **The video
shows whatever was on the screen**, including notifications and the keyboard. It has no sound, and protected screens are
black.

### Annotations

A note in the history, to say what comes next or why, for whoever reads it. It does nothing else.

```bash
android-session-ctl recording-annotation "Now, test filling an input field"
```

```json
{"event": "annotation", "at": 5.1, "time": "2026-11-29T15:30:05.100-06:00", "text": "Now, test filling an input field"}
```

- The text is free form. Several words are joined with spaces; put `--` before text that holds an option's name, such as
  `--yes`.
- It goes into the history only, not the video, and only that of the phone it names.
- It needs a recording open on the phone, within its time limit and not stopped for being idle, and fails otherwise. The
  phone must be connected, but may be locked. A running helper hears of it, so the idle time starts again; it is not
  needed, and not started.
- There can be any number of notes. Each is written at once, so it stands between the commands run before and after it.
  A command still running when a note is added comes after it, since a command's line is written as it finishes; `at`
  gives the order in which they began.
- `at` is when the note was issued, in seconds from the start of the recording. `record stop` does not count notes among
  the commands.
- **It is never redacted.** Do not put passwords or keys in it.

### Demo

[`sample-app/sample-scripts/demo.sh`](sample-app/sample-scripts/demo.sh) records the [sample app](#development) being
driven by many commands, with an annotation before each part. Some commands are meant to be refused or to time out.

**Sample video:** <https://youtu.be/zOH4CPKsk18>

```bash
sample-app/sample-scripts/demo.sh <nickname> [<output folder>]
```

The demo is a chain of smaller scripts in the same folder. `demo.sh` starts the recording, adds the notes and runs
them in this order. Each can also be run by itself, as `<script> <nickname> ...`, from any directory.

| Script | Arguments after the nickname | Starts on | What it does |
|---|---|---|---|
| `restart_app.sh` | | anywhere | starts the app afresh; run before the recording |
| `check_app.sh` | | anywhere | checks the phone, the helper and the app, and restarts it |
| `greet_by_hand.sh` | | home | fills the name and presses Greet, by ref, id and text |
| `load_items.sh` | `<screenshot folder>` | home | waits for slow loading, with refusals and a timeout |
| `open_settings.sh` | | home | opens Settings by coordinates, checks a stale ref; ends on Settings |
| `check_guards.sh` | | Settings | checks that Erase data is guarded; ends on home |
| `use_plugin.sh` | `<screenshot folder> [<log mark>]` | any app screen | the same app through its plugin, the erase and the logs |

So parts can be combined for a shorter task:

```bash
cd sample-app/sample-scripts
./restart_app.sh s22 && ./open_settings.sh s22 && ./check_guards.sh s22
```

- It needs `bash`, `android-session-ctl` on your `PATH` ([Setup](#setup)), and a registered, unlocked phone with the
  resident helper and the sample app on it.
- **It erases the sample app's saved data.**
- The video and its history go to the output folder, `~/Movies/android-session-ctl` unless given, and two screenshots to
  `demo-screenshots` inside it.
- It restarts the app while recording, so **the phone's home screen is in the video** for a moment, with whatever is on
  it.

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
| look | `screen()` (fragments, quick), `ui()` (elements: `find`, `matches`, `has`, `one`, `texts`, `contains_text`), `screenshot(path)`, `pixels()` (`width`, `height`, `rgb(x, y)`) |
| act | `click(target)`, `type(target, text, append=, submit=)`, `press(key, ...)`, `scroll(direction, target=)`, `hide_keyboard()` |
| wait | `wait_for(fn, timeout=, interval=, what=)`, `wait(text=, id=, fragment=, activity=, gone=, timeout=)`, `wait_for_element(target, timeout=)`, `sleep(seconds)` |
| app | `info()`, `launch()`, `stop()`, `restart()` |
| inside | `log_mark()`, `logs(tags=, grep=, since=, package=, crash=, limit=)`; for debug builds `list_files(dir)`, `prefs(file, keys)`; `camera_open()` |
| gallery | `add_picture(file, ahead=0)`, `pick_picture(date, timeout=20)`, `remove_pictures()` |
| files | `add_file(file)`, `pick_file(name, timeout=20)`, `remove_files()` |
| other | `package`, `yes`, `permission_prompts` |

Durations are in seconds. `screen()`, `info()`, `logs()` and `prefs()` return dictionaries. A target is a string as on
the command line, `{"id": ...}`, `{"text": ...}`, or an element taken from `ui()`.

A plugin acts only on its own app. To answer a system permission prompt, say so in that call:

```python
asc.click({"id": "permission_allow_button"}, allow=asc.permission_prompts)
```

`add_picture` and `remove_pictures` are the [picture commands](#pictures), in the folder named after the plugin's
application id. `add_picture` keeps the file's name, and returns `path` and `date`, a `datetime`.

To have the app take that picture, open the system photo picker with the app's own button, then call `pick_picture`:

```python
date = asc.add_picture(file, ahead=3600)["date"]
asc.click({"id": "gallery_button"})  # whatever opens the picker in this app
asc.pick_picture(date)
```

- It taps the picture the picker labels with that date, `Photo taken on Nov 29, 2026 7:25 PM`, presses **Done** or
  **Add** where the picker waits for it, and returns when the app is in front again.
- **Give the picture a date no other has,** as `ahead` does: no photo taken on the phone is dated in the future, and the
  picker lists the newest first. If two pictures have the label, or none shows within `timeout` seconds, none is picked,
  the picker is closed and the call fails.
- It does not look at the picture itself, as the picker may not allow screen captures. Check what the app received.
- **The phone needs English and a 12-hour clock.** Tried with the pickers of a Galaxy A13 (Android 13) and S22 (Android
  16).

`add_file` and `remove_files` are likewise the [file commands](#files). `add_file` returns `path` and `name`, the name
with its random ending.

To have the app take that file, open the system file picker with the app's own button, then call `pick_file`:

```python
name = asc.add_file(file)["name"]
asc.click({"id": "attach_button"})  # whatever opens the file picker in this app
asc.pick_file(name)
```

- It goes to the picker's **Recent** files, wherever the picker opened, searches for the name, taps the file of exactly
  that name, and returns when the app is in front again.
- **Pass the name `add_file` returned.** A name that is not in the app's folder is refused, so another file on the phone
  is not picked by mistake. If several files shown have the name, or none shows within `timeout` seconds, none is
  picked. In each case the picker is closed and the call fails.
- It is made for the system file picker, which Android's `ACTION_OPEN_DOCUMENT` opens, not for another file manager.
- The app has to accept the file's type, or the picker will not let it be picked.
- **The phone needs English.** Tried on a Galaxy A13 (Android 13).

`pixels` fails on a screen that does not allow captures, as some system pickers do not. To act on another app's screen,
name its package in `allow`, as below for a permission prompt.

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

A small program that stays running on the phone, connected to UI Automation. It is not an app, and it knows nothing
about any app.

```
CLI --adb forward (the phone's port)--> helper, already connected --> dump, tap, set text
```

**It is required.** Every command that drives a phone first makes sure the helper answers, and fails if it cannot. Only
`devices`, `register-device`, `registered-devices`, `help`, `helper ...`, the `plugin-...` commands, a plugin's `help`,
`recording-annotation` and `record stop` or `status` work without it. There is no fallback to
`uiautomator dump`.

```bash
android-session-ctl helper install      # build it for this computer, copy it to the phone, start it
android-session-ctl helper status
android-session-ctl helper stop         # and leave it stopped
android-session-ctl helper start [--idle <minutes>] [--port <number>]
android-session-ctl helper upgrade [--force]
```

### Temporary files

Pictures and files put on the phone by this tool are temporary, so that its storage does not fill up. **The helper
removes the folders `Pictures/android-session-ctl` and `Documents/android-session-ctl` of the main user's storage**,
with all that is in them, from the gallery and the file picker too:

| When | |
|---|---|
| It starts | what an earlier helper left, for example because it was killed or the phone restarted. Done before it answers its first command |
| It exits [by itself or on request](#when-it-exits) | idle, or `helper stop` |

- A helper that is **killed** removes nothing: by `helper upgrade`, `install` or `start --idle`, because it hung, or by
  a restart of the phone. The next start does it, so files stay only while no helper is started again.
- **A picture or file lasts as long as the helper.** One added by a command is gone after the idle limit, or if the
  helper is replaced while a plugin is still using it.
- Do not keep anything of your own in those folders.
- Of the files on the phone, only [pictures](#pictures) and [files](#files) added by this tool are covered:
  `add_picture` and `add_file` are the only ways it gives a plugin to put one there. What is written with `adb` by other
  means stays, as does a copy an app made of what it was given.
- Files on this computer are not the helper's to remove: use `tempfile` in a plugin, which cleans up after itself.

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
| `stop` | removes the temporary files, and exits |

It also stops a [recording](#recording) when no request has come for the recording's idle timeout. While a command runs
during a recording, it sends a `ping` every 3 s. A helper that is stopped or killed cannot do this; the recording then
ends at its time limit.

### How it looks, taps and types

| | |
|---|---|
| Looking | the XML `uiautomator dump` would write, made by the same Android class, with a list of the fields showing their [placeholder](#looking-and-acting). It waits for 500 ms without a UI event. A screen still busy after 3 s is read anyway |
| Tapping | happens only if what is under the point is still what was checked; otherwise the tool looks again, up to three times. `tap --yes` checks nothing, and uses `input tap` |
| `type` | taps the field, then sets its text directly, in any characters. `--focused`, and fields that do not accept this, use key presses (printable ASCII) |
| `wait` | on text or ids only, reads again when the screen changes |

A field that reacts only to key presses may behave differently when its text is set directly.

### Ports

The phone's side has no port. On every phone the helper listens on a local socket of the same name,
`android-session-ctl-helper`, so that it can check who is connecting. The port is on the computer: `adb forward` makes
`adb` listen there and pass each connection to that socket on **one** phone. So every phone needs a port of its own.

```
127.0.0.1:8767  --adb-->  phone R5CTA01114F, socket android-session-ctl-helper
127.0.0.1:8768  --adb-->  phone R5CTB1SXKRP, socket android-session-ctl-helper
```

**A phone is always mapped to the same port.** It is the `port` of the phone's entry in [`devices.json`](#devices).

| When | What happens |
|---|---|
| Registration, or else a phone's first command | it gets the lowest free port from **8767** that is no other phone's. If `adb` already forwards a port to its helper, it keeps that one |
| Later commands | the same port, whichever other phones are connected, and in whatever order they are used. A forward that is gone, after a reconnect say, is made again |
| A phone is not connected | its port stays reserved for it |
| Something else holds a phone's port | commands for that phone fail and say what holds it. The phone is not moved |
| `helper install --port <number>`, `helper start --port <number>` | the phone gets that port from then on. Another phone's port, or one in use, is refused. Ports from 1024 to 65535 |
| `helper stop` | the forward is removed; the mapping stays |

- `helper status` shows a phone's `port`, and `adb forward --list` what is forwarded now.
- To free the port of a phone you no longer use, delete its entry from the file, keeping the rest valid JSON.

### Starting and stopping

- `helper install` is needed once for each phone. From then on, a command that finds the helper down starts it again.
  So does a command that loses it half way.
- After `helper stop`, commands fail until `helper start`.
- A tap or a text entry that was sent but not answered is **not repeated**, since it may have happened: the command
  fails and says so.
- Copying it to the phone is always explicit (`install`, `upgrade`). A command warns when the version on the phone is
  not the expected one.
- **Every start removes the [recordings](#recording) left on the phone**, except one still being made. Collect a video
  with `record stop` first.

### When it exits

| When | What happens |
|---|---|
| **Idle** for 10 minutes | it disconnects from UI Automation and exits. `helper start --idle <minutes>` sets another limit, remembered for that phone. It stays while a [recording](#recording) is being made |
| `helper stop` | it is asked to exit, and killed if it is still there about 10 s later. Commands fail until `helper start` |
| `helper upgrade`, `install`, `start --idle` | any running helper is killed, and a new one started |
| It does not start, or hangs | the command kills it |
| It does not answer a request, or cannot read the screen | it is killed. A request that is safe to repeat is first tried on a new one; otherwise the command fails |
| The phone reboots | it is gone. The next command starts it |

- **Idle** means that no authenticated request is being handled, and none has been for the whole limit. Screen changes
  and refused connections do not count. The limit is checked every 5 s, or more often if it is shorter.
- When it exits by itself or on request, it first removes the [temporary files](#temporary-files). Then a disconnect
  that hangs does not keep it: the process is killed after 2 s.
- It exits at once, with the reason in `helper.log`, if it cannot start: for example when its socket name is taken, as
  by a helper already running, or when it cannot connect to UI Automation.

**Stop it before UI Automator tests, Appium or your own `uiautomator dump`.** Android normally allows one UI Automation
connection, and `uiautomator dump` is killed while the helper holds it. Run `helper start` afterwards. It connects
without suspending accessibility services such as TalkBack.

### Security

The helper runs as `shell`, the user `adb` commands run as. It can read the screen, tap and type: the same that
`adb shell uiautomator` and `adb shell input` already can, but it stays running. It is not root. The only files of the
shared storage it deletes are the [temporary ones](#temporary-files).

- The socket on the phone accepts only the `shell` and root users. Other connections are closed unanswered.
- The computer reaches it on `127.0.0.1`, at [the phone's port](#ports), through `adb forward`.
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
- It **can take the socket's name** while the helper is down. The helper then cannot start, and commands fail. The app
  receives no key, request or text.

### Limits

- Tried on a Galaxy A13 with Android 13 and a Galaxy S22 with Android 16. Ed25519 may be missing on older versions; the
  helper then fails to start.
- Not tested: unplugging the cable, a reboot, turning USB debugging off, an emulator, how it reads an animating screen,
  and use alongside Appium. It did survive `adb reconnect`.
- It uses internal Android interfaces, which can change between versions.

## Limits

- A locked phone has to be unlocked by hand.
- Physical actions, such as scanning a code, need a person.
- Screens that set `FLAG_SECURE` give black screenshots.
- `type --focused`, and fields that do not accept their text directly, take printable ASCII only.
- It is not a test framework. For repeatable tests, write Espresso or UI Automator tests.

## Settings

| Variable | Meaning |
|---|---|
| `ANDROID_SESSION_CTL_DEVICE`, `ANDROID_SERIAL` | which device |
| `ANDROID_SESSION_CTL_PLUGINS` | plugin folders, separated like `PATH` |
| `ANDROID_SESSION_CTL_SESSION` | the session ID in a [recording](#recording)'s file names |
| `ANDROID_SESSION_CTL_CONFIG_DIR` | default `~/.config/android-session-ctl`: plugin path, application ids, the helper key, [devices](#devices) |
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
android-session-ctl --plugin-dir sample-app/automation plugin.sample attach-file report.pdf
android-session-ctl --plugin-dir sample-app/automation plugin.sample attach-image photo.png
sample-app/sample-scripts/demo.sh <nickname>     # film a demo on that phone; erases the sample app's data
```

| Path | Contents |
|---|---|
| `android_session_ctl/` | the command (`cli.py`), device actions (`driver.py`), `adb`, screen parsing, plugins, the helper's client |
| `helper/Helper.java` | the program on the phone. Raise `VERSION` when you change it |
| `sample-app/` | a small app, which can also attach an image and a file, its plugin, and in `sample-scripts/` a script that [records](#recording) a demo of them |
| `tests/` | tests with stand-ins for the phone |
