"""OAuth 2.0 authorization-code flow with PKCE for the signed-in creator.

Scopes are read-only: tweet.read, users.read, and offline.access (so the
refresh token can be stored locally). xpulse never requests a write scope.
"""

from __future__ import annotations

import base64
import hashlib
import html
import secrets
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlencode, urlparse

import httpx

from xpulse.errors import AuthError
from xpulse.redact import redact

AUTHORIZE_URL = "https://x.com/i/oauth2/authorize"
TOKEN_URL = "https://api.x.com/2/oauth2/token"
SCOPES = "tweet.read users.read offline.access"
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def generate_pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:128]
    if len(verifier) < 43:
        verifier = (verifier + ("A" * 43))[:43]
    return verifier, pkce_challenge(verifier)


def build_authorize_url(
    *,
    client_id: str,
    redirect_uri: str,
    state: str,
    code_challenge: str,
    scopes: str = SCOPES,
) -> str:
    assert_loopback(redirect_uri)
    query = urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": scopes,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        },
        quote_via=quote,
    )
    return f"{AUTHORIZE_URL}?{query}"


def assert_loopback(redirect_uri: str) -> None:
    parsed = urlparse(redirect_uri)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "http" or host not in _LOOPBACK:
        raise AuthError(
            "Redirect URI must be http on 127.0.0.1, localhost, or ::1 "
            "(for example http://127.0.0.1:8737/callback). "
            "Use 127.0.0.1 in the app settings. localhost can resolve to ::1, and the listener binds 127.0.0.1 unless the URI itself is ::1."
        )
    if parsed.username or parsed.password:
        raise AuthError("Redirect URI must not include a username or password.")
    if parsed.port is None:
        raise AuthError(
            "Redirect URI must include a port, for example http://127.0.0.1:8737/callback."
        )


def exchange_code(
    *,
    client_id: str,
    code: str,
    redirect_uri: str,
    code_verifier: str,
    client_secret: str | None = None,
    token_url: str = TOKEN_URL,
    transport: httpx.BaseTransport | None = None,
) -> dict:
    return _token_request(
        {
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": code_verifier,
        },
        client_id=client_id,
        client_secret=client_secret,
        token_url=token_url,
        transport=transport,
    )


def refresh_access_token(
    *,
    client_id: str,
    refresh_token: str,
    client_secret: str | None = None,
    token_url: str = TOKEN_URL,
    transport: httpx.BaseTransport | None = None,
) -> dict:
    return _token_request(
        {
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": refresh_token,
        },
        client_id=client_id,
        client_secret=client_secret,
        token_url=token_url,
        transport=transport,
    )


def store_token_response(
    secret_store, body: dict, *, client_secret: str | None = None, now: float | None = None
) -> None:
    moment = time.time() if now is None else now
    access = body.get("access_token")
    if not access:
        raise AuthError("Token response did not include an access token.")
    secret_store.set("access_token", str(access))
    if body.get("refresh_token"):
        secret_store.set("refresh_token", str(body["refresh_token"]))
    if body.get("expires_in") is not None:
        try:
            expires_at = int(moment + float(body["expires_in"]))
        except (TypeError, ValueError) as exc:
            raise AuthError("Token response included an invalid expires_in.") from exc
        secret_store.set("expires_at", str(expires_at))
    if client_secret:
        secret_store.set("client_secret", client_secret)


def wait_for_callback(redirect_uri: str, state: str, *, timeout: float = 180) -> str:
    """Listen on the loopback redirect URI until X redirects the browser back."""
    assert_loopback(redirect_uri)
    parsed = urlparse(redirect_uri)
    host = (parsed.hostname or "").lower()
    bind = "::1" if host == "::1" else "127.0.0.1"
    port = parsed.port
    expected_path = parsed.path or "/"
    box: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - stdlib API
            incoming = urlparse(self.path)
            if incoming.path != expected_path:
                _reply(self, 404, "Not found.")
                return
            query = parse_qs(incoming.query)
            got_state = (query.get("state") or [""])[0]
            if got_state != state:
                # A favicon, a browser retry, or another local request must not abort login.
                _reply(
                    self,
                    400,
                    "This request did not match the login in progress. xpulse is still waiting.",
                )
                return
            if query.get("error"):
                box["error"] = str(query["error"][0])[:80]
                _reply(self, 400, "Authorization was declined. You can close this window.")
                return
            code = (query.get("code") or [""])[0]
            if not code:
                box["error"] = "missing code"
                _reply(self, 400, "The authorization response did not include a code.")
                return
            box["code"] = code
            _reply(
                self,
                200,
                "xpulse is signed in. You can close this window and return to the terminal.",
            )

        def log_message(self, fmt: str, *args) -> None:
            return

    try:
        server = ThreadingHTTPServer((bind, port), Handler)
    except OSError as exc:
        raise AuthError(f"Could not listen on {bind}:{port} ({exc.strerror or exc}).") from exc
    server.timeout = 0.5
    deadline = time.monotonic() + timeout
    try:
        while "code" not in box and "error" not in box:
            if time.monotonic() > deadline:
                raise AuthError(
                    "Timed out waiting for the browser sign-in. Run xpulse auth login again."
                )
            server.handle_request()
    finally:
        server.server_close()
    if box.get("error"):
        raise AuthError(f"Authorization failed ({box['error']}).")
    return box["code"]


def run_login(
    *,
    client_id: str,
    redirect_uri: str,
    client_secret: str | None = None,
    no_browser: bool = False,
    timeout: float = 180,
    opener=None,
    console=print,
    transport: httpx.BaseTransport | None = None,
) -> dict:
    """Run PKCE login. Returns the token response and does not print secrets."""
    if not client_id:
        raise AuthError("Missing client id. Set XPULSE_CLIENT_ID or pass --client-id.")
    assert_loopback(redirect_uri)
    verifier, challenge = generate_pkce()
    state = secrets.token_urlsafe(24)
    url = build_authorize_url(
        client_id=client_id,
        redirect_uri=redirect_uri,
        state=state,
        code_challenge=challenge,
    )
    if no_browser:
        console("Open this URL in your browser to authorize xpulse (read-only):")
        console(url)
    else:
        console("Opening a browser to authorize xpulse. The app will request read-only access.")
        console(url)
        if opener is None:
            import webbrowser

            opener = webbrowser.open
        opener(url)
    code = wait_for_callback(redirect_uri, state, timeout=timeout)
    return exchange_code(
        client_id=client_id,
        code=code,
        redirect_uri=redirect_uri,
        code_verifier=verifier,
        client_secret=client_secret,
        transport=transport,
    )


def _token_request(
    data: dict,
    *,
    client_id: str,
    client_secret: str | None,
    token_url: str,
    transport: httpx.BaseTransport | None,
) -> dict:
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    if client_secret:
        basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode("ascii")
        headers["Authorization"] = f"Basic {basic}"
    try:
        with httpx.Client(transport=transport, timeout=30.0, follow_redirects=False) as client:
            response = client.post(token_url, data=data, headers=headers)
    except httpx.HTTPError as exc:
        raise AuthError(f"Could not reach the X token endpoint ({type(exc).__name__}).") from exc
    if response.status_code >= 400:
        raise AuthError(
            f"Token request failed ({response.status_code}): {redact(_safe_body(response))}"
        )
    try:
        body = response.json()
    except ValueError as exc:
        raise AuthError("Token endpoint returned a response that was not JSON.") from exc
    if not isinstance(body, dict) or "access_token" not in body:
        raise AuthError("Token response did not include an access token.")
    return body


def _safe_body(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return "request rejected"
    if isinstance(body, dict):
        detail = (
            body.get("error_description")
            or body.get("error")
            or body.get("detail")
            or "request rejected"
        )
        return str(detail)[:300]
    return "request rejected"


def _reply(handler: BaseHTTPRequestHandler, status: int, message: str) -> None:
    body = (
        '<!DOCTYPE html><html><head><meta charset="utf-8"><title>xpulse</title></head>'
        f"<body><p>{html.escape(message)}</p></body></html>"
    ).encode()
    handler.send_response(status)
    handler.send_header("Content-Type", "text/html; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)
