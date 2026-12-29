"""Local settings and device-wide microphone arbitration. No ambient recording."""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import platform
import re
import sys
import tempfile
from pathlib import Path

SERVICE = "ReadBetween/Qwen-Beijing"
WORKSPACE_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,61}[a-zA-Z0-9]|[a-zA-Z0-9]")
DEFAULTS = {"learning": False, "audio": False, "workspace": "", "keychain": False}


class LocalError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def data_dir():
    default = (Path.home() / "Library" / "Application Support" / "ReadBetween"
               if sys.platform == "darwin" else Path.home() / ".local" / "share" / "readbetween")
    home = Path(os.environ.get("READBETWEEN_HOME") or default).expanduser()
    if not home.is_absolute() or home.is_symlink():
        raise LocalError("storage_unavailable")
    return home


def private_dir(home):
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = home.lstat()
    if home.is_symlink() or not home.is_dir() or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise LocalError("storage_unavailable")


def root(path):
    path = Path(path).resolve(strict=True)
    if not path.is_dir():
        raise LocalError("invalid_input")
    return next((p for p in (path, *path.parents) if (p / ".git").exists()), path)


def settings(home):
    if not home.exists():
        return DEFAULTS.copy()
    private_dir(home)
    conf = home / "settings.json"
    if not conf.exists():
        return DEFAULTS.copy()
    if conf.is_symlink() or not conf.is_file() or conf.stat().st_size > 4096:
        raise LocalError("storage_unavailable")
    try:
        cfg = json.loads(conf.read_text("utf-8"))
        if not isinstance(cfg, dict) or any(
                k not in DEFAULTS or type(v) is not type(DEFAULTS[k]) for k, v in cfg.items()):
            raise ValueError
        if cfg.get("workspace") and not WORKSPACE_RE.fullmatch(cfg["workspace"]):
            raise ValueError
    except (ValueError, UnicodeError):
        raise LocalError("storage_unavailable") from None
    return {**DEFAULTS, **cfg}


def configure(home, **changes):
    private_dir(home)
    with open(home / ".config.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        value = {**settings(home), **changes}
        with tempfile.NamedTemporaryFile("w", dir=home, delete=False) as temp:
            json.dump(value, temp)
        os.replace(temp.name, home / "settings.json")
    return value


def workspace(cfg):
    return (os.environ.get("READBETWEEN_WORKSPACE_ID") or os.environ.get("DASHSCOPE_WORKSPACE_ID")
            or cfg["workspace"]).strip()


def credentials(cfg):
    ws = workspace(cfg)
    key = os.environ.get("DASHSCOPE_API_KEY", "").strip()
    if not key and cfg["keychain"] and ws == cfg["workspace"] and sys.platform == "darwin":
        try:
            from keyring.backends.macOS import Keyring
            key = Keyring().get_password(SERVICE, ws)
        except Exception:
            raise LocalError("no_key") from None
    if not key or not WORKSPACE_RE.fullmatch(ws):
        raise LocalError("no_key")
    return ws, key


@contextlib.contextmanager
def mic_lock(home):
    private_dir(home)
    with open(home / ".mic.lock", "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LocalError("mic_busy") from None
        yield


def doctor(home, cfg):
    from importlib.metadata import version, PackageNotFoundError
    deps = {}
    for p in ("numpy", "sounddevice", "websockets"):
        try:
            deps[p] = version(p)
        except PackageNotFoundError:
            deps[p] = None
    missing = [key for key, value in deps.items() if value is None]
    if deps["websockets"] and deps["websockets"].split(".")[0] not in ("15", "16"):
        missing.append("websockets>=15,<17")
    input_check = "unavailable"
    if deps["sounddevice"]:
        try:
            import sounddevice as sd
            input_check = "detected" if sd.query_devices(kind="input")["max_input_channels"] else "absent"
        except Exception:
            input_check = "unverified"
    private_dir(home)
    with tempfile.TemporaryFile(dir=home):
        pass
    ws = workspace(cfg)
    return dict(platform=platform.system(), python=platform.python_version(), packages=deps,
                needs_install=missing, microphone=input_check, permission="not_tested", network="not_tested",
                workspace_configured=bool(WORKSPACE_RE.fullmatch(ws)),
                key_source=("environment" if os.getenv("DASHSCOPE_API_KEY") else
                            "keychain_not_tested" if cfg['keychain'] and cfg['workspace']==ws else "unset"),
                storage="writable", audio_consent=cfg['audio'], learning=cfg['learning'])
