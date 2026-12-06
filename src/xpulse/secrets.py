"""Token storage.

Order of precedence for each secret:
1. Environment variable
2. The system keychain, when the optional `keyring` package works
3. A mode-0600 JSON file under the xpulse config directory

Nothing in this module prints secret values.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from xpulse.config import config_dir
from xpulse.errors import AuthError

ENV_FOR_KEY = {
    "access_token": "XPULSE_ACCESS_TOKEN",
    "refresh_token": "XPULSE_REFRESH_TOKEN",
    "expires_at": "XPULSE_ACCESS_EXPIRES_AT",
    "bearer_token": "XPULSE_BEARER_TOKEN",
    "client_secret": "XPULSE_CLIENT_SECRET",
}
KEYRING_KEYS = ("access_token", "refresh_token", "bearer_token", "client_secret")
SERVICE = "xpulse"


def secrets_path() -> Path:
    return config_dir() / "secrets.json"


def _backend_mode() -> str:
    return os.environ.get("XPULSE_SECRETS_BACKEND", "auto").strip().lower() or "auto"


def _keyring():
    mode = _backend_mode()
    if mode == "file":
        return None
    try:
        import keyring
    except ImportError as exc:
        if mode == "keyring":
            raise AuthError(
                "XPULSE_SECRETS_BACKEND=keyring but the keyring package is not installed."
            ) from exc
        return None
    try:
        current = keyring.get_keyring()
    except Exception:  # noqa: BLE001 - keyring backends do not share one exception type
        if mode == "keyring":
            raise AuthError("The keyring backend could not be loaded.") from None
        return None
    name = type(current).__name__.lower()
    if "fail" in name or "null" in name:
        if mode == "keyring":
            raise AuthError("No usable keychain backend is available.")
        return None
    return keyring


class SecretStore:
    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory or config_dir()

    @property
    def path(self) -> Path:
        return self.directory / "secrets.json"

    def _read_file(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise AuthError(f"Secret file {self.path} is not valid JSON.") from exc
        if not isinstance(data, dict):
            raise AuthError(f"Secret file {self.path} must be a JSON object.")
        return {str(key): str(value) for key, value in data.items() if value is not None}

    def _write_file(self, data: dict) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            os.chmod(self.directory, 0o700)
        payload = json.dumps(data, indent=2) + "\n"
        temp = self.path.with_suffix(".json.tmp")
        # Create the file at 0600 instead of writing it world-readable and chmodding after.
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        mode = 0o600 if os.name == "posix" else 0o666
        descriptor = os.open(temp, flags, mode)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(payload)
        temp.replace(self.path)
        if os.name == "posix":
            os.chmod(self.path, 0o600)

    def _keyring_get(self, key: str) -> str | None:
        if key not in KEYRING_KEYS:
            return None
        ring = _keyring()
        if ring is None:
            return None
        try:
            value = ring.get_password(SERVICE, key)
        except Exception:  # noqa: BLE001 - keyring backends do not share one exception type
            return None
        return value or None

    def _keyring_set(self, key: str, value: str) -> bool:
        if key not in KEYRING_KEYS:
            return False
        ring = _keyring()
        if ring is None:
            return False
        try:
            ring.set_password(SERVICE, key, value)
        except Exception as exc:  # noqa: BLE001 - keyring backends do not share one exception type
            if _backend_mode() == "keyring":
                raise AuthError(f"Could not write to the keychain ({type(exc).__name__}).") from exc
            return False
        return True

    def _keyring_delete(self, key: str) -> None:
        if key not in KEYRING_KEYS:
            return
        ring = _keyring()
        if ring is None:
            return
        try:
            ring.delete_password(SERVICE, key)
        except Exception:  # noqa: BLE001 - keyring backends do not share one exception type
            return

    def source_of(self, key: str) -> str:
        env_name = ENV_FOR_KEY.get(key)
        if env_name and os.environ.get(env_name):
            return "env"
        if self._keyring_get(key):
            return "keyring"
        if self._read_file().get(key):
            return "file"
        return "missing"

    def get(self, key: str) -> str | None:
        env_name = ENV_FOR_KEY.get(key)
        if env_name and os.environ.get(env_name):
            return os.environ[env_name]
        chained = self._keyring_get(key)
        if chained:
            return chained
        return self._read_file().get(key)

    def set(self, key: str, value: str) -> None:
        if key not in ENV_FOR_KEY:
            raise AuthError(f"Unknown secret {key}.")
        if self._keyring_set(key, value):
            data = self._read_file()
            if key in data:
                data.pop(key, None)
                self._write_file(data)
            return
        data = self._read_file()
        data[key] = value
        self._write_file(data)

    def delete(self, key: str) -> None:
        self._keyring_delete(key)
        data = self._read_file()
        if key in data:
            data.pop(key, None)
            self._write_file(data)

    def describe(self) -> list[tuple[str, str]]:
        return [(key, self.source_of(key)) for key in ENV_FOR_KEY]
