"""Local configuration. Secrets never live in this file."""

from __future__ import annotations

import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo

from xpulse.errors import XPulseError
from xpulse.timeutil import load_timezone

CONFIG_KEYS = ("timezone", "db_path", "client_id", "redirect_uri", "username", "user_id")
DEFAULT_REDIRECT = "http://127.0.0.1:8737/callback"


def config_dir() -> Path:
    override = os.environ.get("XPULSE_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "xpulse"


def data_dir() -> Path:
    override = os.environ.get("XPULSE_DATA_DIR")
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "share"
    return base / "xpulse"


def config_path() -> Path:
    return config_dir() / "config.json"


def default_db_path() -> Path:
    return data_dir() / "xpulse.sqlite3"


def load_config() -> dict:
    path = config_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise XPulseError(f"Config file {path} is not valid JSON ({exc}).") from exc
    if not isinstance(data, dict):
        raise XPulseError(f"Config file {path} must be a JSON object.")
    return {key: value for key, value in data.items() if key in CONFIG_KEYS}


def save_config(data: dict) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    clean = {key: data[key] for key in CONFIG_KEYS if data.get(key) not in (None, "")}
    path.write_text(json.dumps(clean, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if os.name == "posix":
        path.chmod(0o600)


def update_config(**changes: str) -> dict:
    unknown = set(changes) - set(CONFIG_KEYS)
    if unknown:
        raise XPulseError("Unknown config key. You can set: " + ", ".join(CONFIG_KEYS) + ".")
    if "timezone" in changes:
        load_timezone(changes["timezone"])
    data = load_config()
    for key, value in changes.items():
        data[key] = value
    save_config(data)
    return data


def system_timezone_name() -> str | None:
    """IANA name from TZ, or from the /etc/localtime symlink. None when unknown."""
    raw = os.environ.get("TZ")
    if raw and _valid_zone(raw):
        return raw
    try:
        target = os.readlink("/etc/localtime")
    except OSError:
        return None
    marker = "zoneinfo/"
    if marker not in target:
        return None
    name = target.split(marker, 1)[1]
    return name if _valid_zone(name) else None


def _valid_zone(name: str) -> bool:
    try:
        ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        return False
    return True


def timezone_choice(config: dict | None = None, override: str | None = None) -> tuple[str, str]:
    """Return (name, source). source is flag, env, config, system, or utc."""
    if override:
        return override, "flag"
    env = os.environ.get("XPULSE_TIMEZONE")
    if env:
        return env, "env"
    config = load_config() if config is None else config
    configured = config.get("timezone")
    if configured:
        return str(configured), "config"
    system = system_timezone_name()
    if system:
        return system, "system"
    return "UTC", "utc"


def resolve_timezone_name(config: dict | None = None, override: str | None = None) -> str:
    name, _source = timezone_choice(config, override)
    return name


def resolve_db_path(config: dict | None = None, override: str | None = None) -> Path:
    if override:
        return Path(override).expanduser()
    env = os.environ.get("XPULSE_DB")
    if env:
        return Path(env).expanduser()
    config = load_config() if config is None else config
    if config.get("db_path"):
        return Path(str(config["db_path"])).expanduser()
    return default_db_path()
