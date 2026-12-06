"""Keep tests off the real home directory, keychain, and any ambient API keys."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolated_xpulse_env(tmp_path, monkeypatch):
    monkeypatch.setenv("XPULSE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("XPULSE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("XPULSE_SECRETS_BACKEND", "file")
    for name in (
        "XPULSE_DB",
        "XPULSE_TIMEZONE",
        "XPULSE_CLIENT_ID",
        "XPULSE_CLIENT_SECRET",
        "XPULSE_ACCESS_TOKEN",
        "XPULSE_REFRESH_TOKEN",
        "XPULSE_ACCESS_EXPIRES_AT",
        "XPULSE_BEARER_TOKEN",
        "XPULSE_LLM_API_KEY",
        "XPULSE_LLM_BASE_URL",
        "XPULSE_LLM_MODEL",
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "OPENAI_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)
    return tmp_path
