"""App plugins. They live with the app they describe; this tool is told where to look."""

import hashlib
import importlib.util
import inspect
import json
import os
import re
import sys
from pathlib import Path

from .adb import CtlError
from .asc import AppSession
from .driver import check_package

_NAMESPACE_RE = re.compile(r"[a-z0-9][a-z0-9-]*")


def config_directory(env=None):
    env = os.environ if env is None else env
    return Path(env.get("ANDROID_SESSION_CTL_CONFIG_DIR") or Path.home() / ".config" / "android-session-ctl")


def load_config(env=None):
    file = config_directory(env) / "config.json"
    config = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}
    config.setdefault("pluginDirs", [])
    config.setdefault("packages", {})  # plugin name -> the application id to drive instead of its default
    return config


def _save_config(config, env):
    directory = config_directory(env)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "config.json").write_text(f"{json.dumps(config, indent=2, ensure_ascii=False)}\n", encoding="utf-8")


def add_plugin_dir(directory, env=None):
    path = os.path.abspath(directory)
    if not os.path.isdir(path):
        raise CtlError(f"Not a directory: {path}")
    config = load_config(env)
    if path not in config["pluginDirs"]:
        config["pluginDirs"].append(path)
    _save_config(config, env)
    return config["pluginDirs"]


def remove_plugin_dir(directory, env=None):
    path = os.path.abspath(directory)
    config = load_config(env)
    if path not in config["pluginDirs"]:
        raise CtlError(f"Not on the plugin path: {path}")
    config["pluginDirs"].remove(path)
    _save_config(config, env)
    return config["pluginDirs"]


def set_plugin_package(namespace, package, env=None):
    """Save which application id a plugin drives on this computer; None goes back to its default."""
    config = load_config(env)
    if package is None:
        config["packages"].pop(namespace, None)
    else:
        config["packages"][namespace] = check_package(package)
    _save_config(config, env)


def _import_file(namespace, file):
    """Run a plugin's file as a module, leaving no __pycache__ in the app's repository."""
    digest = hashlib.sha256(file.encode()).hexdigest()[:12]
    name = f"android_session_ctl_plugin_{namespace.replace('-', '_')}_{digest}"
    spec = importlib.util.spec_from_file_location(name, file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses, among others, look themselves up there
    writes = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    except BaseException:
        del sys.modules[name]
        raise
    finally:
        sys.dont_write_bytecode = writes
    return module


def _is_method(plugin, name):
    """Whether the class, or one it extends, defines a public method of that name."""
    if name.startswith("_"):
        return False
    for cls in plugin.__mro__[:-1]:  # all but `object`
        if name in vars(cls):
            return inspect.isfunction(vars(cls)[name]) or isinstance(vars(cls)[name], (staticmethod, classmethod))
    return False


class Plugins:
    def __init__(self, flag_dirs=(), app=None, env=None):
        """Directories in priority order: --plugin-dir, then the environment, then the saved path.
        `app` is --app: the application id for the plugin being invoked."""
        env = os.environ if env is None else env
        self.app = None if app is None else check_package(app)
        config = load_config(env)
        self.saved = config["packages"]
        self.invoked = None  # what package_for says about the plugin, once one runs
        from_env = [d for d in env.get("ANDROID_SESSION_CTL_PLUGINS", "").split(os.pathsep) if d]
        self.dirs = (
            [{"dir": os.path.abspath(d), "from": "--plugin-dir"} for d in flag_dirs]
            + [{"dir": os.path.abspath(d), "from": "env"} for d in from_env]
            + [{"dir": d, "from": "config"} for d in config["pluginDirs"]]
        )
        self.loaded = {}

    def found(self):
        """Every `<namespace>.py` on the path; the first of a name wins."""
        found = []
        first = {}
        for entry in self.dirs:
            try:
                names = sorted(os.listdir(entry["dir"]))
            except OSError:
                continue  # e.g. a repository that has been moved
            for name in names:
                namespace = name.removesuffix(".py")
                if not name.endswith(".py") or not _NAMESPACE_RE.fullmatch(namespace):
                    continue
                file = os.path.join(entry["dir"], name)
                if first.get(namespace) == file:
                    continue
                shadowed = {"shadowedBy": first[namespace]} if namespace in first else {}
                found.append({"namespace": namespace, "file": file, "from": entry["from"], **shadowed})
                first.setdefault(namespace, file)
        return found

    def load(self, namespace):
        if namespace in self.loaded:
            return self.loaded[namespace]
        entry = next((p for p in self.found() if p["namespace"] == namespace and "shadowedBy" not in p), None)
        if not entry:
            searched = ", ".join(d["dir"] for d in self.dirs) or "(no directories; add one with `plugin-path add <dir>`)"
            raise CtlError(f"No plugin '{namespace}'. Looked in: {searched}")
        plugin = getattr(_import_file(namespace, entry["file"]), "Plugin", None)
        if not isinstance(plugin, type):
            raise CtlError(f"{entry['file']} must define `class Plugin`")
        if not isinstance(getattr(plugin, "package", None), str):
            raise CtlError(f'{entry["file"]}: Plugin needs `package = "<application id>"`')
        self.loaded[namespace] = plugin
        return plugin

    def package_for(self, namespace):
        """The application id a plugin drives: --app, else the saved one, else the plugin's default."""
        plugin = self.load(namespace)
        saved = self.saved.get(namespace)
        if self.app:
            package, source = self.app, "--app"
        elif saved:
            package, source = saved, "saved"
        else:
            package, source = plugin.package, "default"
        return {"plugin": namespace, "package": package, "from": source, "default": plugin.package}

    def _covers(self, namespace, plugin, package):
        """Whether a plugin's guards cover an app: its default id, the ids it recognises as variants of itself,
        and whatever it has been pointed at."""
        variants = getattr(plugin, "variants", None)
        return (
            package == plugin.package
            or package == self.saved.get(namespace)
            or bool(self.invoked and self.invoked["plugin"] == namespace and package == self.invoked["package"])
            or bool(variants and re.search(variants, package))
        )

    def guards_for(self, package):
        """The guards every plugin declares for an app. A plugin that cannot be loaded stops the action: its guards
        might have forbidden it."""
        guards = []
        for entry in self.found():
            if "shadowedBy" in entry:
                continue
            try:
                plugin = self.load(entry["namespace"])
            except Exception as err:
                raise CtlError(f"Cannot read safety guards, {entry['file']} failed to load: {err}. Fix it or pass --yes.") from None
            if self._covers(entry["namespace"], plugin, package):
                guards.extend(getattr(plugin, "guards", []))
        return guards

    def invoke(self, namespace, args, driver):
        plugin = self.load(namespace)
        command, *rest = args or ["help"]
        name = command.replace("-", "_")
        self.invoked = self.package_for(namespace)
        instance = plugin(AppSession(driver, self.invoked["package"]))
        if not _is_method(plugin, name):
            raise CtlError(f"Plugin '{namespace}' has no method '{command}'. See: plugin.{namespace} help")
        method = getattr(instance, name)
        try:
            inspect.signature(method).bind(*rest)
        except TypeError as err:
            raise CtlError(f"plugin.{namespace} {command}: {err}. See: plugin.{namespace} help") from None
        return method(*rest)
