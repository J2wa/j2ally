"""Official OAuth 2.0 + PKCE authentication for ChatGPT Plus/Pro (Sign in with ChatGPT)
and Google Gemini Account Sign-In (Google Desktop OAuth 2.0).

Pure Python (stdlib + requests); no Qt, no browser cookie scraping, and no plaintext
token logging. Tokens are returned in memory for optional Windows DPAPI encryption.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import secrets
import threading
import time
from urllib.parse import parse_qs, urlencode, urlparse
import uuid
import webbrowser

import requests

from .core import CoachError, safe_error

# Official OpenAI Sign in with ChatGPT (Open-Source / Local Desktop) endpoints
CHATGPT_ISSUER = "https://auth.openai.com"
CHATGPT_AUTHORIZE_URL = "https://auth.openai.com/api/accounts/authorize"
CHATGPT_TOKEN_URL = "https://auth.openai.com/api/accounts/oauth/token"
CHATGPT_RESOURCE = "https://api.openai.com/v1"
CHATGPT_USAGE_URL = "https://chatgpt.com/#settings/Usage"
CHATGPT_DYNAMIC_CLIENT = "dynamic_agent_client"
CHATGPT_AGENT_NAME = "ACES Ally"
CHATGPT_SCOPES = (
    "openid",
    "profile",
    "email",
    "offline_access",
    "resource.invoke",
    "chatgpt.tokens.use.direct",
)
CHATGPT_PLAN_SCOPE = "chatgpt.tokens.use.direct"

# Official Google Desktop OAuth 2.0 endpoints for Gemini API
GOOGLE_ISSUER = "https://accounts.google.com"
GOOGLE_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_OAUTH_SCOPES = (
    "openid",
    "email",
    "profile",
    "https://www.googleapis.com/auth/generative-language.retriever",
    "https://www.googleapis.com/auth/cloud-platform",
)

CALLBACK_PATH = "/auth/callback"


def new_host_id() -> str:
    """Generate a persistent installation host ID (urn:uuid:...) per OpenAI SIWC spec."""
    return f"urn:uuid:{uuid.uuid4()}"


def pkce_pair() -> tuple[str, str]:
    """Return (code_verifier, S256 code_challenge) without base64url padding."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def decode_jwt_claims(token: str) -> dict:
    """Decode the JSON payload of a JWT without external dependencies."""
    if not isinstance(token, str) or token.count(".") != 2:
        raise CoachError("Authentication provider returned a malformed identity token.")
    payload_b64 = token.split(".")[1]
    padded = payload_b64 + "=" * (-len(payload_b64) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        claims = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise CoachError("Could not read identity token claims.") from exc
    if not isinstance(claims, dict):
        raise CoachError("Identity token claims must be a JSON object.")
    return claims


def validate_id_token_claims(
    id_token: str,
    expected_issuer: str,
    expected_audience: str,
    expected_nonce: str,
    now: float | None = None,
) -> dict:
    """Validate OIDC ID-token issuer, audience, nonce, and expiration claims."""
    claims = decode_jwt_claims(id_token)
    now = time.time() if now is None else now
    iss = str(claims.get("iss", "")).rstrip("/")
    expected_iss = expected_issuer.rstrip("/")
    valid_issuers = {expected_iss}
    if expected_iss == GOOGLE_ISSUER:
        valid_issuers.add("accounts.google.com")
    if iss not in valid_issuers:
        raise CoachError("Identity token issuer mismatch. Sign in again.")
    aud = claims.get("aud")
    aud_list = aud if isinstance(aud, list) else [aud]
    if expected_audience and expected_audience not in aud_list:
        raise CoachError("Identity token audience does not match this app registration.")
    if expected_nonce and claims.get("nonce") != expected_nonce:
        raise CoachError("Identity token nonce mismatch. Sign in again.")
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or exp < now - 60:
        raise CoachError("Identity token is expired. Sign in again.")
    if not claims.get("sub"):
        raise CoachError("Identity token is missing a subject identifier.")
    return claims


@dataclass
class AuthSession:
    """In-memory OAuth session for ChatGPT Subscription or Google OAuth."""

    provider: str  # "chatgpt_subscription" | "google_oauth"
    email: str
    subject: str
    client_id: str
    access_token: str
    refresh_token: str = ""
    id_token: str = ""
    client_secret: str = ""
    project_id: str = ""
    host_id: str = ""
    expires_at: float = 0.0
    scopes: tuple[str, ...] = ()

    def __repr__(self) -> str:
        return (
            f"AuthSession(provider={self.provider!r}, email={self.email!r}, "
            f"client_id={self.client_id!r}, expires_at={self.expires_at!r})"
        )

    def is_expired(self, margin: float = 60.0, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        return bool(self.expires_at) and (now + margin >= self.expires_at)

    def has_chatgpt_plan_scope(self) -> bool:
        return CHATGPT_PLAN_SCOPE in self.scopes

    def to_dict(self) -> dict:
        return {
            "provider": self.provider,
            "email": self.email,
            "subject": self.subject,
            "client_id": self.client_id,
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "id_token": self.id_token,
            "client_secret": self.client_secret,
            "project_id": self.project_id,
            "host_id": self.host_id,
            "expires_at": self.expires_at,
            "scopes": list(self.scopes),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "AuthSession":
        if not isinstance(data, dict):
            raise CoachError("Invalid saved authentication session.")
        return cls(
            provider=str(data.get("provider", "")),
            email=str(data.get("email", "")),
            subject=str(data.get("subject", "")),
            client_id=str(data.get("client_id", "")),
            access_token=str(data.get("access_token", "")),
            refresh_token=str(data.get("refresh_token", "")),
            id_token=str(data.get("id_token", "")),
            client_secret=str(data.get("client_secret", "")),
            project_id=str(data.get("project_id", "")),
            host_id=str(data.get("host_id", "")),
            expires_at=float(data.get("expires_at", 0.0) or 0.0),
            scopes=tuple(str(s) for s in (data.get("scopes") or [])),
        )


_CALLBACK_HTML_OK = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>ACES Ally — Signed In</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#081228;color:#edf3ff;font:16px/1.5 system-ui,-apple-system,Segoe UI,sans-serif}
.card{max-width:440px;padding:32px;border-radius:16px;background:#0d1b3a;border:1px solid #2f7bff;text-align:center}
h1{margin:0 0 8px;font-size:22px}p{margin:0;color:#9fb4d6}</style></head>
<body><div class="card"><h1>Connected to ACES Ally</h1><p>Authorization complete. You may close this browser tab and return to ACES Ally.</p></div></body></html>"""

_CALLBACK_HTML_ERR = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>ACES Ally — Sign-in Cancelled</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#081228;color:#edf3ff;font:16px/1.5 system-ui,-apple-system,Segoe UI,sans-serif}
.card{max-width:440px;padding:32px;border-radius:16px;background:#0d1b3a;border:1px solid #e05a47;text-align:center}
h1{margin:0 0 8px;font-size:22px}p{margin:0;color:#9fb4d6}</style></head>
<body><div class="card"><h1>Sign-in did not complete</h1><p>You may close this tab and return to ACES Ally to try again.</p></div></body></html>"""


class LoopbackOAuthServer:
    """Temporary HTTP loopback listener strictly on 127.0.0.1 at /auth/callback."""

    def __init__(self, preferred_ports: tuple[int, ...] = (1455, 0)):
        self.server: HTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.received = threading.Event()
        self.params: dict[str, str] = {}
        self.redirect_uri = ""
        self._preferred_ports = preferred_ports

    def start(self) -> str:
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                parsed = urlparse(self.path)
                if parsed.path != CALLBACK_PATH:
                    self.send_response(404)
                    self.end_headers()
                    return
                query = {k: v[0] for k, v in parse_qs(parsed.query, keep_blank_values=True).items() if v}
                owner.params = query
                ok = "code" in query and "error" not in query
                body = (_CALLBACK_HTML_OK if ok else _CALLBACK_HTML_ERR).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                owner.received.set()

            def log_message(self, format, *args):
                # Never log OAuth codes or state tokens to stderr.
                return

        last_err = None
        for port in self._preferred_ports:
            try:
                self.server = HTTPServer(("127.0.0.1", port), Handler)
                break
            except OSError as exc:
                last_err = exc
        if self.server is None:
            raise CoachError(f"Could not start local OAuth callback listener: {last_err}")
        actual_port = self.server.server_address[1]
        self.redirect_uri = f"http://127.0.0.1:{actual_port}{CALLBACK_PATH}"
        self.server.timeout = 0.25

        def serve():
            while not self.received.is_set() and self.server is not None:
                try:
                    self.server.handle_request()
                except OSError:
                    break

        self.thread = threading.Thread(target=serve, daemon=True, name="aces-oauth-loopback")
        self.thread.start()
        return self.redirect_uri

    def wait(self, timeout: float = 180.0, cancel=None) -> dict[str, str]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if cancel is not None and cancel.is_set():
                raise CoachError("Sign-in cancelled.")
            if self.received.wait(0.15):
                return dict(self.params)
        raise CoachError("Sign-in timed out waiting for browser authorization.")

    def close(self):
        self.received.set()
        if self.server is not None:
            try:
                self.server.server_close()
            except OSError:
                pass
            self.server = None


def _post_form(url: str, data: dict, provider_name: str, transport=None, timeout=(10, 20)) -> dict:
    try:
        fn = transport.post if transport is not None else requests.post
        with fn(
            url,
            data=data,
            headers={"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"},
            timeout=timeout,
        ) as resp:
            try:
                body = resp.json()
            except ValueError:
                body = {}
            if resp.status_code >= 400:
                err_code = body.get("error") if isinstance(body, dict) else None
                if err_code == "invalid_grant":
                    raise CoachError(f"{provider_name}: authorization expired or revoked. Please sign in again.")
                if err_code == "access_denied":
                    raise CoachError(f"{provider_name}: access was denied. Approve the requested permissions to continue.")
                raise CoachError(f"{provider_name}: OAuth token request failed (HTTP {resp.status_code}).")
            if not isinstance(body, dict) or not body.get("access_token"):
                raise CoachError(f"{provider_name}: token response did not include an access token.")
            return body
    except CoachError:
        raise
    except requests.RequestException as exc:
        raise CoachError(f"{provider_name}: network error during sign-in ({safe_error(exc)}).") from exc


class ChatGPTAuthClient:
    """Official OpenAI Sign in with ChatGPT (PKCE OAuth + ChatGPT plan usage)."""

    @staticmethod
    def build_authorize_url(
        redirect_uri: str,
        state: str,
        nonce: str,
        code_challenge: str,
        host_id: str,
        client_id: str | None = None,
        id_token_hint: str | None = None,
        login_hint: str | None = None,
    ) -> str:
        effective_client = (client_id or "").strip() or CHATGPT_DYNAMIC_CLIENT
        params = {
            "client_id": effective_client,
            "ext_agent_host_id": host_id,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "scope": " ".join(CHATGPT_SCOPES),
            "resource": CHATGPT_RESOURCE,
            "state": state,
            "nonce": nonce,
            "code_challenge_method": "S256",
            "code_challenge": code_challenge,
        }
        if effective_client == CHATGPT_DYNAMIC_CLIENT:
            params["agent_name_hint"] = CHATGPT_AGENT_NAME
        else:
            if id_token_hint:
                params["id_token_hint"] = id_token_hint
            if login_hint:
                params["login_hint"] = login_hint
        return f"{CHATGPT_AUTHORIZE_URL}?{urlencode(params)}"

    @staticmethod
    def exchange_code(
        code: str,
        issued_client_id: str,
        code_verifier: str,
        redirect_uri: str,
        expected_nonce: str,
        host_id: str,
        transport=None,
        now: float | None = None,
    ) -> AuthSession:
        if not issued_client_id or issued_client_id == CHATGPT_DYNAMIC_CLIENT:
            raise CoachError("ChatGPT registration did not return an issued client ID. Try signing in again.")
        body = _post_form(
            CHATGPT_TOKEN_URL,
            {
                "grant_type": "authorization_code",
                "client_id": issued_client_id,
                "code": code,
                "code_verifier": code_verifier,
                "redirect_uri": redirect_uri,
                "resource": CHATGPT_RESOURCE,
            },
            "ChatGPT",
            transport=transport,
        )
        id_token = body.get("id_token", "")
        if not isinstance(id_token, str) or not id_token:
            raise CoachError("ChatGPT did not return a verifiable identity token.")
        claims = validate_id_token_claims(id_token, CHATGPT_ISSUER, issued_client_id, expected_nonce, now=now)
        scopes = tuple(str(body.get("scope", "")).split())
        if CHATGPT_PLAN_SCOPE not in scopes:
            raise CoachError(
                "ChatGPT sign-in succeeded, but ChatGPT plan usage permission was not granted. "
                "Enable ChatGPT plan usage on an eligible Plus or Pro account and try again."
            )
        current = time.time() if now is None else now
        expires_in = int(body.get("expires_in", 3600) or 3600)
        return AuthSession(
            provider="chatgpt_subscription",
            email=str(claims.get("email") or claims.get("name") or claims.get("sub")),
            subject=str(claims["sub"]),
            client_id=issued_client_id,
            access_token=str(body["access_token"]),
            refresh_token=str(body.get("refresh_token", "")),
            id_token=id_token,
            host_id=host_id,
            expires_at=current + expires_in,
            scopes=scopes,
        )

    @staticmethod
    def refresh_session(session: AuthSession, transport=None, now: float | None = None) -> AuthSession:
        if not session.refresh_token:
            raise CoachError("ChatGPT session expired and has no refresh token. Sign in with ChatGPT again.")
        body = _post_form(
            CHATGPT_TOKEN_URL,
            {
                "grant_type": "refresh_token",
                "client_id": session.client_id,
                "refresh_token": session.refresh_token,
                "resource": CHATGPT_RESOURCE,
            },
            "ChatGPT",
            transport=transport,
        )
        current = time.time() if now is None else now
        expires_in = int(body.get("expires_in", 3600) or 3600)
        scopes = tuple(str(body.get("scope", "")).split()) or session.scopes
        return AuthSession(
            provider="chatgpt_subscription",
            email=session.email,
            subject=session.subject,
            client_id=session.client_id,
            access_token=str(body["access_token"]),
            refresh_token=str(body.get("refresh_token") or session.refresh_token),
            id_token=str(body.get("id_token") or session.id_token),
            host_id=session.host_id,
            expires_at=current + expires_in,
            scopes=scopes,
        )

    @classmethod
    def sign_in(
        cls,
        host_id: str,
        existing_session: AuthSession | None = None,
        custom_client_id: str = "",
        open_browser=webbrowser.open,
        cancel=None,
        timeout: float = 180.0,
        transport=None,
    ) -> AuthSession:
        verifier, challenge = pkce_pair()
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        known_client = custom_client_id.strip() or (existing_session.client_id if existing_session else "")
        server = LoopbackOAuthServer(preferred_ports=(1455, 0))
        try:
            redirect_uri = server.start()
            auth_url = cls.build_authorize_url(
                redirect_uri=redirect_uri,
                state=state,
                nonce=nonce,
                code_challenge=challenge,
                host_id=host_id,
                client_id=known_client or None,
                id_token_hint=(existing_session.id_token if existing_session and not custom_client_id.strip() else None),
                login_hint=(existing_session.email if existing_session and not custom_client_id.strip() else None),
            )
            open_browser(auth_url)
            callback = server.wait(timeout=timeout, cancel=cancel)
        finally:
            server.close()

        if callback.get("state") != state:
            raise CoachError("ChatGPT sign-in state mismatch. Please try again.")
        if callback.get("error"):
            err = callback["error"]
            if err == "access_denied":
                raise CoachError("ChatGPT sign-in was cancelled or permission was denied.")
            raise CoachError(f"ChatGPT sign-in failed ({err}).")
        code = callback.get("code", "")
        if not code:
            raise CoachError("ChatGPT did not return an authorization code.")

        returned_client = callback.get("client_id", "").strip()
        if known_client:
            if returned_client and returned_client != known_client:
                raise CoachError("ChatGPT returned a mismatched client registration ID.")
            issued_client_id = known_client
        else:
            issued_client_id = returned_client

        session = cls.exchange_code(
            code=code,
            issued_client_id=issued_client_id,
            code_verifier=verifier,
            redirect_uri=redirect_uri,
            expected_nonce=nonce,
            host_id=host_id,
            transport=transport,
        )
        if existing_session and existing_session.subject and session.subject != existing_session.subject and not custom_client_id.strip():
            raise CoachError("Signed in to a different ChatGPT account than the active profile. Sign out first to switch accounts.")
        return session


def parse_google_client_secret(raw_text: str) -> tuple[str, str, str]:
    """Parse Google Cloud Console Desktop OAuth client_secret.json -> (client_id, client_secret, project_id)."""
    try:
        data = json.loads(raw_text)
    except ValueError as exc:
        raise CoachError("Selected file is not valid JSON.") from exc
    node = data.get("installed") or data.get("web") if isinstance(data, dict) else None
    if not isinstance(node, dict) or not node.get("client_id"):
        raise CoachError("Expected a Google Desktop OAuth JSON file with an 'installed.client_id' field.")
    return (
        str(node["client_id"]).strip(),
        str(node.get("client_secret", "")).strip(),
        str(node.get("project_id", "")).strip(),
    )


class GoogleOAuthClient:
    """Official Google Desktop OAuth 2.0 + PKCE for authenticating to Gemini API."""

    @staticmethod
    def build_authorize_url(
        client_id: str,
        redirect_uri: str,
        state: str,
        nonce: str,
        code_challenge: str,
        login_hint: str | None = None,
    ) -> str:
        if not client_id.strip():
            raise CoachError("Enter your Google Desktop OAuth Client ID or import client_secret.json first.")
        params = {
            "client_id": client_id.strip(),
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(GOOGLE_OAUTH_SCOPES),
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
            "nonce": nonce,
            "code_challenge_method": "S256",
            "code_challenge": code_challenge,
        }
        if login_hint:
            params["login_hint"] = login_hint
        return f"{GOOGLE_AUTHORIZE_URL}?{urlencode(params)}"

    @staticmethod
    def exchange_code(
        code: str,
        client_id: str,
        client_secret: str,
        code_verifier: str,
        redirect_uri: str,
        expected_nonce: str,
        project_id: str = "",
        transport=None,
        now: float | None = None,
    ) -> AuthSession:
        payload = {
            "grant_type": "authorization_code",
            "client_id": client_id.strip(),
            "code": code,
            "code_verifier": code_verifier,
            "redirect_uri": redirect_uri,
        }
        if client_secret.strip():
            payload["client_secret"] = client_secret.strip()
        body = _post_form(GOOGLE_TOKEN_URL, payload, "Google", transport=transport)
        id_token = body.get("id_token", "")
        email = "Google account"
        subject = ""
        if isinstance(id_token, str) and id_token:
            claims = validate_id_token_claims(id_token, GOOGLE_ISSUER, client_id.strip(), expected_nonce, now=now)
            email = str(claims.get("email") or claims.get("sub"))
            subject = str(claims.get("sub", ""))
        current = time.time() if now is None else now
        expires_in = int(body.get("expires_in", 3600) or 3600)
        scopes = tuple(str(body.get("scope", "")).split())
        return AuthSession(
            provider="google_oauth",
            email=email,
            subject=subject,
            client_id=client_id.strip(),
            client_secret=client_secret.strip(),
            project_id=project_id.strip(),
            access_token=str(body["access_token"]),
            refresh_token=str(body.get("refresh_token", "")),
            id_token=id_token if isinstance(id_token, str) else "",
            expires_at=current + expires_in,
            scopes=scopes,
        )

    @staticmethod
    def refresh_session(session: AuthSession, transport=None, now: float | None = None) -> AuthSession:
        if not session.refresh_token:
            raise CoachError("Google OAuth session expired and has no refresh token. Sign in with Google again.")
        payload = {
            "grant_type": "refresh_token",
            "client_id": session.client_id,
            "refresh_token": session.refresh_token,
        }
        if session.client_secret:
            payload["client_secret"] = session.client_secret
        body = _post_form(GOOGLE_TOKEN_URL, payload, "Google", transport=transport)
        current = time.time() if now is None else now
        expires_in = int(body.get("expires_in", 3600) or 3600)
        scopes = tuple(str(body.get("scope", "")).split()) or session.scopes
        return AuthSession(
            provider="google_oauth",
            email=session.email,
            subject=session.subject,
            client_id=session.client_id,
            client_secret=session.client_secret,
            project_id=session.project_id,
            access_token=str(body["access_token"]),
            refresh_token=str(body.get("refresh_token") or session.refresh_token),
            id_token=str(body.get("id_token") or session.id_token),
            expires_at=current + expires_in,
            scopes=scopes,
        )

    @classmethod
    def sign_in(
        cls,
        client_id: str,
        client_secret: str = "",
        project_id: str = "",
        login_hint: str | None = None,
        open_browser=webbrowser.open,
        cancel=None,
        timeout: float = 180.0,
        transport=None,
    ) -> AuthSession:
        verifier, challenge = pkce_pair()
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        server = LoopbackOAuthServer(preferred_ports=(0,))
        try:
            redirect_uri = server.start()
            auth_url = cls.build_authorize_url(
                client_id=client_id,
                redirect_uri=redirect_uri,
                state=state,
                nonce=nonce,
                code_challenge=challenge,
                login_hint=login_hint,
            )
            open_browser(auth_url)
            callback = server.wait(timeout=timeout, cancel=cancel)
        finally:
            server.close()

        if callback.get("state") != state:
            raise CoachError("Google sign-in state mismatch. Please try again.")
        if callback.get("error"):
            err = callback["error"]
            if err == "access_denied":
                raise CoachError("Google sign-in was cancelled or denied.")
            raise CoachError(f"Google sign-in failed ({err}).")
        code = callback.get("code", "")
        if not code:
            raise CoachError("Google did not return an authorization code.")
        return cls.exchange_code(
            code=code,
            client_id=client_id,
            client_secret=client_secret,
            code_verifier=verifier,
            redirect_uri=redirect_uri,
            expected_nonce=nonce,
            project_id=project_id,
            transport=transport,
        )
