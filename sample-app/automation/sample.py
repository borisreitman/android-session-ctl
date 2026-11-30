# Plugin for the sample app: the smallest complete example of a logical view.
#
#   android-session-ctl --plugin-dir sample-app/automation plugin.sample status

# Each screen, by elements only it has: one near its top and one near its bottom, so that one still shows if it is
# scrolled.
SCREENS = {
    "home": {"name_input", "settings_button"},
    "settings": {"greet_count_text", "erase_button"},
    "attachments": {"attach_image_button", "file_text"},
}


class Plugin:
    package = "com.example.sessionctl"

    # Controls that only --yes may press, also through the core `click` and `tap`.
    guards = [{"id": "erase_button", "reason": "Erase data deletes the app's saved state"}]

    def __init__(self, asc):
        self.asc = asc

    def help(self):
        return {
            "namespace": "sample",
            "methods": {
                "status": "status — installed version, running, current screen.",
                "screen": "screen — the current screen and what it shows.",
                "open": "open <home|settings|attachments> — go to a screen, starting the app if needed.",
                "greet": "greet <name> — fill in the name, press Greet, return the greeting.",
                "load": "load — press Load items, wait for them, return them.",
                "state": "state — saved values, read from the app's preferences (debug build).",
                "restart": "restart — stop the app and start it again.",
                "logs": "logs [mark] — the app's SAMPLE log lines, optionally since a mark.",
                "erase": "erase — press Erase data (needs --yes).",
                "attach-image": "attach-image <picture> — put a picture from this computer on the phone and attach it.",
                "attach-file": "attach-file <file> — put a file, such as a PDF, on the phone and attach it.",
            },
        }

    # ---- the logical view ----------------------------------------------------

    # Which screen is up, from the elements the resident helper sees. None if the app is not in front.
    def _where(self):
        ids = [e.id for e in self.asc.ui().all if e.package == self.asc.package]
        if not ids:
            return None
        return next((name for name, markers in SCREENS.items() if markers.intersection(ids)), "unknown")

    def _known(self):
        at = self._where()
        return at if at in SCREENS else None

    def status(self):
        info = self.asc.info()
        return {**info, "screen": self._where() if info.get("pid") else None}

    def screen(self):
        screen = self._where()
        if not screen:
            return {"screen": None, "note": "The app is not in front. Use: open home"}
        ui = self.asc.ui()

        def text(element_id):
            element = ui.find({"id": element_id})
            return element.text if element else None

        if screen == "home":
            return {
                "screen": screen,
                "name": text("name_input"),
                "greeting": text("greeting_text") or None,
                "load": text("load_status"),
                "items": [e.text for e in ui.matches({"id": "item_name"})],
            }
        if screen == "settings":
            checkbox = ui.find({"id": "notify_checkbox"})
            return {"screen": screen, "greetings": text("greet_count_text"), "notifications": checkbox.checked if checkbox else None}
        if screen == "attachments":
            return {"screen": screen, "image": text("image_text"), "file": text("file_text")}
        return {"screen": screen, "texts": ui.texts()}

    # ---- actions -------------------------------------------------------------

    def open(self, destination="home"):
        if destination not in SCREENS:
            raise ValueError(f"open takes {', '.join(SCREENS)}")
        at = self._where()
        if not at:
            self.asc.launch()
        if at not in SCREENS:  # just launched, say, with nothing drawn yet
            at = self.asc.wait_for(self._known, what="one of the app's screens", timeout=15)
        if at == destination:
            return {"screen": at}
        self.asc.hide_keyboard()  # else Back would only close it
        if at != "home":  # the other screens are reached from home
            self.asc.press("back")
            self.asc.wait_for(lambda: self._where() == "home", what="the home screen", timeout=10)
        if destination != "home":
            self.asc.click({"id": f"{destination}_button"})
        self.asc.wait_for(lambda: self._where() == destination, what=f"the {destination} screen", timeout=10)
        return {"screen": destination}

    def greet(self, *words):
        name = " ".join(words)
        if not name:
            raise ValueError("usage: greet <name>")
        self.open("home")
        self.asc.type({"id": "name_input"}, name)
        self.asc.click({"id": "greet_button"})
        shown = self.asc.wait_for_element({"id": "greeting_text", "text": f"Hello, {name}!"}, timeout=10)
        return {"greeting": shown.text}

    def load(self):
        self.open("home")
        self.asc.click({"id": "load_button"})
        self.asc.wait(text="Loaded ", timeout=15)
        return {"items": [e.text for e in self.asc.ui().matches({"id": "item_name"})]}

    def state(self):
        # Named keys only: the file also holds a token that must stay on the phone.
        return self.asc.prefs("sample", ["greet_count", "notifications"])

    def restart(self):
        self.asc.restart()
        return self.open("home")

    def logs(self, since=None):
        return self.asc.logs(tags=["SAMPLE"], since=since)

    def attach_image(self, path):
        self.open("attachments")
        self.asc.remove_pictures()  # so that no earlier one has the same date
        date = self.asc.add_picture(path, ahead=3600)["date"]
        self.asc.click({"id": "attach_image_button"})
        self.asc.pick_picture(date)
        shown = self.asc.wait_for(
            lambda: self.asc.ui().find({"id": "image_text"}).text.startswith("Image: ") and self.screen(),
            what="the attached image",
            timeout=10,
        )
        return {"image": shown["image"]}

    def attach_file(self, path):
        self.open("attachments")
        name = self.asc.add_file(path)["name"]
        self.asc.click({"id": "attach_file_button"})
        self.asc.pick_file(name)
        shown = self.asc.wait_for(
            lambda: self.asc.ui().find({"id": "file_text"}).text.startswith(f"File: {name}, ") and self.screen(),
            what="the attached file",
            timeout=10,
        )
        return {"file": shown["file"]}

    def erase(self):
        self.open("settings")
        self.asc.click({"id": "erase_button"})
        return self.state()
