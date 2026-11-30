"""The `asc` object every plugin gets: the driver, bound to the plugin's app.

Actions (click, type, press, scroll, hide_keyboard) are refused when another app is on screen. `pick_picture` and
`pick_file` are made for the system's photo and file pickers, and act there.
To act on a system prompt, say so in that one call:

    asc.click({"id": "permission_allow_foreground_only_button"}, allow=asc.permission_prompts)

Durations are in seconds.
"""

import time
from pathlib import Path

from .ui import show_target

PERMISSION_PROMPTS = ("com.google.android.permissioncontroller", "com.android.permissioncontroller")


class AppSession:
    def __init__(self, driver, package):
        self.driver = driver
        self.package = package

    @property
    def yes(self):
        """Whether --yes was given."""
        return self.driver.yes

    def sleep(self, seconds):
        time.sleep(seconds)

    # looking
    def screen(self):
        return self.driver.screen(self.package)

    def ui(self):
        return self.driver.ui()

    def screenshot(self, path=None):
        return self.driver.screenshot(path)

    def pixels(self):
        """The colors on screen: `width`, `height` and `rgb(x, y)`."""
        return self.driver.pixels()

    # acting, on this app only unless a call passes `allow`: a package or a list of them
    @property
    def permission_prompts(self):
        return PERMISSION_PROMPTS

    def _only(self, allow):
        extra = [allow] if isinstance(allow, str) else list(allow or [])
        return [self.package, *extra]

    def click(self, target, allow=None):
        return self.driver.click(target, only=self._only(allow))

    def type(self, target, text, allow=None, append=False, submit=False):
        return self.driver.type(target, text, append=append, submit=submit, only=self._only(allow))

    def press(self, *keys, allow=None):
        return self.driver.press(*keys, only=self._only(allow))

    def scroll(self, direction="down", allow=None, target=None):
        return self.driver.scroll(direction, target=target, only=self._only(allow))

    def hide_keyboard(self, allow=None):
        """Close the keyboard if it is up; does nothing otherwise."""
        return self.driver.hide_keyboard(only=self._only(allow))

    # waiting
    def wait_for(self, fn, **options):
        return self.driver.wait_for(fn, **options)

    def wait(self, **criteria):
        return self.driver.wait(**{"package": self.package, **criteria})

    def wait_for_element(self, target, **options):
        """Wait for an element and return it."""
        return self.wait_for(lambda: self.ui().find(target), **{"what": show_target(target), **options})

    # the app
    def info(self):
        return self.driver.app_info(self.package)

    def launch(self):
        return self.driver.launch(self.package)

    def stop(self):
        return self.driver.stop(self.package)

    def restart(self):
        return self.driver.restart(self.package)

    # the phone's gallery: only a folder named after this app is written to or deleted
    def add_picture(self, file, ahead=0):
        return self.driver.add_picture(file, f"{self.package}/{Path(file).name}", ahead)

    def remove_pictures(self):
        return self.driver.remove_pictures(self.package)

    def pick_picture(self, date, timeout=20):
        """Pick the picture of this date in the system photo picker, which the app has just opened."""
        return self.driver.pick_picture(date, self.package, timeout)

    # the phone's files: likewise, only a folder named after this app
    def add_file(self, file):
        return self.driver.add_file(file, f"{self.package}/{Path(file).name}")

    def remove_files(self):
        return self.driver.remove_files(self.package)

    def pick_file(self, name, timeout=20):
        """Pick the file of this name, as `add_file` returned it, in the system file picker the app has just opened."""
        return self.driver.pick_file(f"{self.package}/{name}", self.package, timeout)

    # its insides (private files need a debuggable build)
    def log_mark(self):
        return self.driver.log_mark()

    def logs(self, **options):
        return self.driver.logs(**options)

    def list_files(self, directory="."):
        return self.driver.list_files(self.package, directory)

    def prefs(self, file, keys):
        return self.driver.prefs(self.package, file, keys)

    def camera_open(self):
        return self.package in self.driver.camera_clients()
