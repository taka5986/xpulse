"""OAuth PKCE, loopback checks, and the local secret file."""

from __future__ import annotations

import socket
import threading
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from xpulse.auth import (
    SCOPES,
    assert_loopback,
    build_authorize_url,
    exchange_code,
    generate_pkce,
    pkce_challenge,
    run_login,
    store_token_response,
    wait_for_callback,
)
from xpulse.cli import main
from xpulse.errors import AuthError
from xpulse.redact import redact
from xpulse.secrets import SecretStore


def test_pkce_matches_rfc7636_appendix_b():
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    assert pkce_challenge(verifier) == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_generated_pkce_is_s256_and_long_enough():
    verifier, challenge = generate_pkce()
    assert 43 <= len(verifier) <= 128
    assert challenge == pkce_challenge(verifier)
    assert "/" not in challenge and "+" not in challenge and "=" not in challenge


def test_authorize_url_is_read_only_pkce():
    url = build_authorize_url(
        client_id="client-fixture",
        redirect_uri="http://127.0.0.1:8737/callback",
        state="state-fixture",
        code_challenge="challenge-fixture",
    )
    assert url.startswith("https://x.com/i/oauth2/authorize?")
    assert "code_challenge_method=S256" in url
    assert "tweet.write" not in url
    assert "like.write" not in url
    assert "follows.write" not in url
    for scope in SCOPES.split():
        assert scope in url
    assert SCOPES == "tweet.read users.read offline.access"


def test_redirect_must_be_loopback():
    with pytest.raises(AuthError):
        assert_loopback("https://example.com/callback")
    with pytest.raises(AuthError):
        assert_loopback("http://example.com/callback")
    with pytest.raises(AuthError):
        assert_loopback("http://127.0.0.1/callback")


def test_callback_ignores_a_bad_state_and_returns_the_code():
    port = _free_port()
    uri = f"http://127.0.0.1:{port}/callback"
    box: dict[str, str] = {}

    def run():
        try:
            box["code"] = wait_for_callback(uri, "good-state", timeout=5)
        except AuthError as exc:
            box["error"] = str(exc)

    thread = threading.Thread(target=run)
    thread.start()
    _wait_for_port(port)
    bad = httpx.get(uri, params={"code": "nope", "state": "wrong"}, timeout=2)
    assert bad.status_code == 400
    assert "still waiting" in bad.text
    assert thread.is_alive()
    stray = httpx.get(f"http://127.0.0.1:{port}/favicon.ico", timeout=2, follow_redirects=False)
    assert stray.status_code == 404
    assert thread.is_alive()
    ok = httpx.get(uri, params={"code": "auth-code-fixture", "state": "good-state"}, timeout=2)
    assert ok.status_code == 200
    assert "auth-code-fixture" not in ok.text
    thread.join(timeout=5)
    assert box["code"] == "auth-code-fixture"
    assert "error" not in box


def test_exchange_code_posts_the_verifier_and_stores_a_private_file():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = request.content.decode()
        seen["auth"] = request.headers.get("authorization", "")
        return httpx.Response(
            200,
            json={
                "token_type": "bearer",
                "access_token": "access-fixture",
                "refresh_token": "refresh-fixture",
                "expires_in": 7200,
            },
        )

    body = exchange_code(
        client_id="client-fixture",
        code="auth-code-fixture",
        redirect_uri="http://127.0.0.1:8737/callback",
        code_verifier="verifier-fixture",
        client_secret="secret-fixture",
        transport=httpx.MockTransport(handler),
    )
    assert "code_verifier=verifier-fixture" in seen["body"]
    assert "grant_type=authorization_code" in seen["body"]
    assert seen["auth"].startswith("Basic ")
    assert "secret-fixture" not in seen["auth"]
    store = SecretStore()
    store_token_response(store, body, client_secret="secret-fixture", now=1_700_000_000)
    assert store.get("access_token") == "access-fixture"
    assert store.get("refresh_token") == "refresh-fixture"
    assert store.source_of("access_token") == "file"
    mode = store.path.stat().st_mode & 0o777
    assert mode == 0o600


def test_status_and_config_do_not_print_secret_values(capsys):
    SecretStore().set("bearer_token", "bearer-fixture-value")
    assert main(["auth", "status"]) == 0
    assert main(["config", "show"]) == 0
    printed = capsys.readouterr().out
    assert "bearer-fixture-value" not in printed
    assert "bearer_token: file" in printed


def test_config_refuses_to_store_a_token():
    assert main(["config", "set", "access_token", "nope"]) == 1
    assert main(["config", "set", "timezone", "Asia/Shanghai"]) == 0
    assert main(["config", "set", "redirect_uri", "https://example.com/callback"]) == 1


def test_run_login_exchanges_the_callback_code(monkeypatch):
    port = _free_port()
    uri = f"http://127.0.0.1:{port}/callback"
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = request.content.decode()
        return httpx.Response(
            200,
            json={
                "token_type": "bearer",
                "access_token": "access-fixture",
                "refresh_token": "refresh-fixture",
                "expires_in": 7200,
            },
        )

    def opener(url: str) -> None:
        query = parse_qs(urlparse(url).query)
        assert query["code_challenge_method"] == ["S256"]
        assert "tweet.write" not in query["scope"][0]

        def hit():
            _wait_for_port(port)
            response = httpx.get(
                uri, params={"code": "auth-code-fixture", "state": query["state"][0]}, timeout=2
            )
            assert response.status_code == 200

        threading.Thread(target=hit).start()

    body = run_login(
        client_id="client-fixture",
        redirect_uri=uri,
        no_browser=False,
        opener=opener,
        console=lambda *_args, **_kwargs: None,
        transport=httpx.MockTransport(handler),
        timeout=5,
    )
    assert body["access_token"] == "access-fixture"
    assert "code_verifier" in seen["body"]
    assert "auth-code-fixture" in seen["body"]


def test_login_without_a_client_id_does_not_traceback_on_eof(monkeypatch, capsys):
    monkeypatch.delenv("XPULSE_CLIENT_ID", raising=False)

    def _eof(_prompt):
        raise EOFError

    monkeypatch.setattr("builtins.input", _eof)
    assert main(["auth", "login"]) == 1
    assert "XPULSE_CLIENT_ID" in capsys.readouterr().err


def test_redact_strips_bearer_and_assigned_secrets():
    cleaned = redact("Authorization: Bearer access-fixture-token access_token=refresh-looking")
    assert "access-fixture-token" not in cleaned
    assert "refresh-looking" not in cleaned
    assert "[redacted]" in cleaned


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _wait_for_port(port: int) -> None:
    for _ in range(50):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                return
        except OSError:
            import time

            time.sleep(0.02)
    raise AssertionError(f"callback server did not listen on {port}")
