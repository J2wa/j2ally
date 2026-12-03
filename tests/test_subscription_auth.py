"""Tests for Subscription Mode: OpenAI Sign in with ChatGPT (PKCE OAuth),
Google Desktop OAuth 2.0, OpenAI Responses streaming, silent refresh, and UI flows.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
import time
from urllib.parse import parse_qs, urlparse

import pytest
import requests

from compass.auth import (
    AuthSession,
    CHATGPT_AUTHORIZE_URL,
    CHATGPT_DYNAMIC_CLIENT,
    CHATGPT_ISSUER,
    CHATGPT_PLAN_SCOPE,
    CHATGPT_RESOURCE,
    CHATGPT_TOKEN_URL,
    ChatGPTAuthClient,
    GOOGLE_AUTHORIZE_URL,
    GOOGLE_ISSUER,
    GOOGLE_TOKEN_URL,
    GoogleOAuthClient,
    LoopbackOAuthServer,
    decode_jwt_claims,
    new_host_id,
    parse_google_client_secret,
    pkce_pair,
    validate_id_token_claims,
)
from compass.core import ApiConfig, CoachError, list_google_models, safe_error, stream_google
from compass.openai_provider import (
    fallback_openai_models,
    generate_openai_json,
    list_openai_models,
    preferred_openai_model,
    stream_openai,
)
from compass.recovery import stream_with_fallback
from compass.transport import Cancellation


def _make_jwt(claims: dict) -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "RS256", "typ": "JWT"}).encode()).rstrip(b"=").decode()
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"{header}.{payload}.fakesig"


class FakeResponse:
    def __init__(self, status_code=200, body=None, lines=None):
        self.status_code = status_code
        self._body = body
        self._lines = lines or []
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        self.closed = True

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body

    def iter_content(self, chunk_size=1):
        for chunk in self._lines:
            yield chunk if isinstance(chunk, bytes) else chunk.encode("utf-8")


class FakeTransport:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self.handler("POST", url, kwargs)

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self.handler("GET", url, kwargs)


# ---------------- PKCE & JWT Validation ----------------


def test_pkce_pair_matches_rfc7636():
    verifier, challenge = pkce_pair()
    assert len(verifier) >= 43
    assert "=" not in challenge
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    assert challenge == expected


def test_validate_id_token_claims_success_and_rejections():
    now = 1_700_000_000.0
    valid = _make_jwt({
        "iss": CHATGPT_ISSUER,
        "aud": "client-123",
        "nonce": "nonce-abc",
        "sub": "user-42",
        "email": "founder@acesintelligence.ai",
        "exp": now + 3600,
    })
    claims = validate_id_token_claims(valid, CHATGPT_ISSUER, "client-123", "nonce-abc", now=now)
    assert claims["email"] == "founder@acesintelligence.ai"
    assert decode_jwt_claims(valid)["sub"] == "user-42"

    # Bad issuer
    with pytest.raises(CoachError, match="issuer"):
        validate_id_token_claims(valid, "https://evil.example", "client-123", "nonce-abc", now=now)
    # Bad audience
    with pytest.raises(CoachError, match="audience"):
        validate_id_token_claims(valid, CHATGPT_ISSUER, "wrong-client", "nonce-abc", now=now)
    # Bad nonce
    with pytest.raises(CoachError, match="nonce"):
        validate_id_token_claims(valid, CHATGPT_ISSUER, "client-123", "wrong-nonce", now=now)
    # Expired
    with pytest.raises(CoachError, match="expired"):
        validate_id_token_claims(valid, CHATGPT_ISSUER, "client-123", "nonce-abc", now=now + 4000)


# ---------------- Loopback OAuth Listener ----------------


def test_loopback_oauth_server_receives_callback():
    server = LoopbackOAuthServer(preferred_ports=(0,))
    redirect_uri = server.start()
    try:
        assert redirect_uri.startswith("http://127.0.0.1:")
        assert redirect_uri.endswith("/auth/callback")
        parsed = urlparse(redirect_uri)
        # Non-callback path returns 404 and does not satisfy wait()
        resp_404 = requests.get(f"http://127.0.0.1:{parsed.port}/other", timeout=2)
        assert resp_404.status_code == 404

        def hit_callback():
            r = requests.get(f"{redirect_uri}?code=abc123&state=xyz&client_id=issued_01", timeout=2)
            assert r.status_code == 200
            assert "ACES Ally" in r.text

        t = threading.Thread(target=hit_callback)
        t.start()
        params = server.wait(timeout=3.0)
        t.join(timeout=3.0)
        assert params == {"code": "abc123", "state": "xyz", "client_id": "issued_01"}
    finally:
        server.close()


# ---------------- ChatGPT Sign-In (Official SIWC) ----------------


def test_chatgpt_sign_in_dynamic_registration_and_refresh():
    host_id = new_host_id()
    assert host_id.startswith("urn:uuid:")
    captured_auth_url = {}

    def fake_browser(url: str):
        captured_auth_url["url"] = url
        q = parse_qs(urlparse(url).query)
        redirect = q["redirect_uri"][0]
        state = q["state"][0]
        captured_auth_url["nonce"] = q["nonce"][0]

        def send_cb():
            requests.get(f"{redirect}?code=authcode-1&state={state}&client_id=client_dyn_99", timeout=2)

        threading.Thread(target=send_cb, daemon=True).start()

    def token_handler(method, url, kwargs):
        assert url == CHATGPT_TOKEN_URL
        data = kwargs["data"]
        if data["grant_type"] == "authorization_code":
            assert data["client_id"] == "client_dyn_99"
            assert data["resource"] == CHATGPT_RESOURCE
            id_tok = _make_jwt({
                "iss": CHATGPT_ISSUER,
                "aud": "client_dyn_99",
                "nonce": captured_auth_url["nonce"],
                "sub": "acct-sub-1",
                "email": "exec@acesintelligence.ai",
                "exp": time.time() + 3600,
            })
            return FakeResponse(200, {
                "access_token": "cg_access_1",
                "refresh_token": "cg_refresh_1",
                "id_token": id_tok,
                "expires_in": 3600,
                "scope": f"openid profile email offline_access resource.invoke {CHATGPT_PLAN_SCOPE}",
            })
        elif data["grant_type"] == "refresh_token":
            assert data["refresh_token"] == "cg_refresh_1"
            return FakeResponse(200, {
                "access_token": "cg_access_2",
                "refresh_token": "cg_refresh_2",
                "expires_in": 3600,
                "scope": f"openid profile email offline_access resource.invoke {CHATGPT_PLAN_SCOPE}",
            })
        raise AssertionError(f"Unexpected grant: {data}")

    transport = FakeTransport(token_handler)
    session = ChatGPTAuthClient.sign_in(
        host_id=host_id,
        open_browser=fake_browser,
        timeout=5.0,
        transport=transport,
    )
    assert captured_auth_url["url"].startswith(CHATGPT_AUTHORIZE_URL)
    q = parse_qs(urlparse(captured_auth_url["url"]).query)
    assert q["client_id"] == [CHATGPT_DYNAMIC_CLIENT]
    assert q["agent_name_hint"] == ["ACES Ally"]
    assert q["ext_agent_host_id"] == [host_id]
    assert q["code_challenge_method"] == ["S256"]

    assert session.provider == "chatgpt_subscription"
    assert session.email == "exec@acesintelligence.ai"
    assert session.client_id == "client_dyn_99"
    assert session.access_token == "cg_access_1"
    assert session.has_chatgpt_plan_scope()

    # Reauth URL omits agent_name_hint and passes id_token_hint / login_hint
    reauth_url = ChatGPTAuthClient.build_authorize_url(
        redirect_uri="http://127.0.0.1:1455/auth/callback",
        state="s2",
        nonce="n2",
        code_challenge="ch2",
        host_id=host_id,
        client_id=session.client_id,
        id_token_hint=session.id_token,
        login_hint=session.email,
    )
    rq = parse_qs(urlparse(reauth_url).query)
    assert rq["client_id"] == ["client_dyn_99"]
    assert "agent_name_hint" not in rq
    assert rq["login_hint"] == ["exec@acesintelligence.ai"]

    # Refresh rotates tokens
    refreshed = ChatGPTAuthClient.refresh_session(session, transport=transport)
    assert refreshed.access_token == "cg_access_2"
    assert refreshed.refresh_token == "cg_refresh_2"
    assert refreshed.client_id == "client_dyn_99"


def test_chatgpt_sign_in_rejects_missing_plan_scope():
    host_id = new_host_id()
    nonce_holder = {}

    def fake_browser(url: str):
        q = parse_qs(urlparse(url).query)
        nonce_holder["nonce"] = q["nonce"][0]
        threading.Thread(
            target=lambda: requests.get(f"{q['redirect_uri'][0]}?code=c1&state={q['state'][0]}&client_id=cid_1", timeout=2),
            daemon=True,
        ).start()

    def token_handler(method, url, kwargs):
        id_tok = _make_jwt({
            "iss": CHATGPT_ISSUER,
            "aud": "cid_1",
            "nonce": nonce_holder["nonce"],
            "sub": "sub-1",
            "email": "free@example.com",
            "exp": time.time() + 3600,
        })
        return FakeResponse(200, {
            "access_token": "tok_no_plan",
            "id_token": id_tok,
            "expires_in": 3600,
            "scope": "openid profile email",
        })

    with pytest.raises(CoachError, match="ChatGPT plan usage permission was not granted"):
        ChatGPTAuthClient.sign_in(
            host_id=host_id,
            open_browser=fake_browser,
            timeout=5.0,
            transport=FakeTransport(token_handler),
        )


# ---------------- Google Desktop OAuth ----------------


def test_parse_google_client_secret_and_oauth_sign_in():
    raw = json.dumps({
        "installed": {
            "client_id": "12345.apps.googleusercontent.com",
            "client_secret": "GOCSPX-secret",
            "project_id": "aces-gemini-proj",
        }
    })
    cid, csec, proj = parse_google_client_secret(raw)
    assert cid == "12345.apps.googleusercontent.com"
    assert csec == "GOCSPX-secret"
    assert proj == "aces-gemini-proj"

    with pytest.raises(CoachError):
        parse_google_client_secret('{"bad": true}')

    nonce_holder = {}

    def fake_browser(url: str):
        assert url.startswith(GOOGLE_AUTHORIZE_URL)
        q = parse_qs(urlparse(url).query)
        nonce_holder["nonce"] = q["nonce"][0]
        threading.Thread(
            target=lambda: requests.get(f"{q['redirect_uri'][0]}?code=g_code_1&state={q['state'][0]}", timeout=2),
            daemon=True,
        ).start()

    def token_handler(method, url, kwargs):
        assert url == GOOGLE_TOKEN_URL
        data = kwargs["data"]
        if data["grant_type"] == "authorization_code":
            id_tok = _make_jwt({
                "iss": GOOGLE_ISSUER,
                "aud": cid,
                "nonce": nonce_holder["nonce"],
                "sub": "goog-sub-1",
                "email": "partner@acesintelligence.ai",
                "exp": time.time() + 3600,
            })
            return FakeResponse(200, {
                "access_token": "ya29.access_1",
                "refresh_token": "1//refresh_1",
                "id_token": id_tok,
                "expires_in": 3600,
                "scope": "openid email profile https://www.googleapis.com/auth/generative-language.retriever",
            })
        return FakeResponse(200, {
            "access_token": "ya29.access_2",
            "expires_in": 3600,
        })

    transport = FakeTransport(token_handler)
    sess = GoogleOAuthClient.sign_in(
        client_id=cid,
        client_secret=csec,
        project_id=proj,
        open_browser=fake_browser,
        timeout=5.0,
        transport=transport,
    )
    assert sess.provider == "google_oauth"
    assert sess.email == "partner@acesintelligence.ai"
    assert sess.project_id == "aces-gemini-proj"
    assert sess.access_token == "ya29.access_1"

    refreshed = GoogleOAuthClient.refresh_session(sess, transport=transport)
    assert refreshed.access_token == "ya29.access_2"
    assert refreshed.refresh_token == "1//refresh_1"


# ---------------- OpenAI Responses Provider & Google OAuth Headers ----------------


def test_list_openai_models_supports_siwc_and_platform_shapes():
    # SIWC shape: {"models": [{"slug": ..., "visibility": "list"}]}
    t_siwc = FakeTransport(lambda m, u, kw: FakeResponse(200, {
        "models": [
            {"slug": "gpt-5.4", "visibility": "list"},
            {"slug": "gpt-5.4-mini", "visibility": "list"},
            {"slug": "internal-hidden", "visibility": "hidden"},
            {"slug": "text-embedding-3-small", "visibility": "list"},
        ]
    }))
    siwc_models = list_openai_models("cg_tok", transport=t_siwc)
    assert siwc_models == ["gpt-5.4", "gpt-5.4-mini"]
    assert preferred_openai_model(siwc_models) == "gpt-5.4-mini"
    assert fallback_openai_models("gpt-5.4", siwc_models) == ["gpt-5.4-mini"]

    # Platform API shape: {"data": [{"id": ...}]}
    t_plat = FakeTransport(lambda m, u, kw: FakeResponse(200, {
        "data": [
            {"id": "gpt-4.1-mini"},
            {"id": "gpt-4.1"},
            {"id": "whisper-1"},
            {"id": "dall-e-3"},
        ]
    }))
    plat_models = list_openai_models("sk-key", transport=t_plat)
    assert "gpt-4.1-mini" in plat_models
    assert "gpt-4.1" in plat_models
    assert "whisper-1" not in plat_models


def test_stream_openai_and_generate_json_and_fallback():
    sse = [
        'data: {"type":"response.output_text.delta","delta":"Hello "}\n\n',
        'data: {"type":"response.output_text.delta","delta":"from ChatGPT plan."}\n\n',
        'data: {"type":"response.completed","response":{"status":"completed"}}\n\n',
    ]
    transport = FakeTransport(lambda m, u, kw: FakeResponse(200, lines=sse))
    cfg = ApiConfig("", "gpt-4.1-mini", "", "nova-3", "en", provider="chatgpt_subscription", auth_token="cg_tok_secret")
    chunks = []
    out = stream_openai(cfg, "Introduce Aces Intelligence", chunks.append, screenshot=b"\x89PNG\r\n\x1a\n", transport=transport)
    assert out == "Hello from ChatGPT plan."
    assert chunks[-1] == "Hello from ChatGPT plan."

    # Verify request payload complies with official Responses API requirements
    _, url, kw = transport.calls[0]
    assert url == "https://api.openai.com/v1/responses"
    assert kw["headers"]["Authorization"] == "Bearer cg_tok_secret"
    assert kw["json"]["store"] is False
    assert kw["json"]["stream"] is True
    assert any(part.get("type") == "input_image" for part in kw["json"]["input"][0]["content"])

    # Practice JSON generation
    json_sse = [
        'data: {"type":"response.output_text.delta","delta":"{\\"questions\\":[]}"}\n\n',
        'data: {"type":"response.completed","response":{"status":"completed"}}\n\n',
    ]
    j_transport = FakeTransport(lambda m, u, kw: FakeResponse(200, lines=json_sse))
    raw_json = generate_openai_json(cfg, "sys", "task", {"resume": "r"}, Cancellation(), j_transport)
    assert raw_json == '{"questions":[]}'

    # stream_with_fallback dispatches to OpenAI when config.is_openai()
    fb_transport = FakeTransport(lambda m, u, kw: FakeResponse(200, lines=sse))
    fb_out = stream_with_fallback(cfg, "Question", lambda _: None, Cancellation(), transport=fb_transport)
    assert fb_out == "Hello from ChatGPT plan."


def test_google_oauth_headers_sent_to_gemini(monkeypatch):
    captured = {}

    def fake_get(url, **kwargs):
        captured["get_headers"] = kwargs["headers"]
        return FakeResponse(200, {
            "models": [{"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]}]
        })

    monkeypatch.setattr(requests, "get", fake_get)
    models = list_google_models("", auth_token="ya29.oauth_token", project_id="aces-proj-1")
    assert models == ["gemini-2.5-flash"]
    assert captured["get_headers"]["Authorization"] == "Bearer ya29.oauth_token"
    assert captured["get_headers"]["x-goog-user-project"] == "aces-proj-1"
    assert "x-goog-api-key" not in captured["get_headers"]

    # stream_google with gemini_oauth
    sse = ['data: {"candidates":[{"content":{"parts":[{"text":"OAuth Gemini works"}]},"finishReason":"STOP"}]}\n\n']
    transport = FakeTransport(lambda m, u, kw: FakeResponse(200, lines=sse))
    cfg = ApiConfig("", "gemini-2.5-flash", "", "nova-3", "en", provider="gemini_oauth", auth_token="ya29.oauth_token", google_project="aces-proj-1")
    out = stream_google(cfg, "Hi", lambda _: None, transport=transport)
    assert out == "OAuth Gemini works"
    _, _, kw = transport.calls[0]
    assert kw["headers"]["Authorization"] == "Bearer ya29.oauth_token"
    assert kw["headers"]["x-goog-user-project"] == "aces-proj-1"
    assert "x-goog-api-key" not in kw["headers"]


def test_safe_error_redacts_bearer_tokens():
    err = RuntimeError("Failed with Authorization: Bearer ya29.supersecret_token_999 and cg_tok")
    msg = safe_error(err, "cg_tok")
    assert "ya29.supersecret_token_999" not in msg
    assert "cg_tok" not in msg


# ---------------- Qt UI End-to-End Subscription Mode Tests ----------------


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _wait_until(app, predicate, timeout=4.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def test_ui_chatgpt_subscription_signin_stream_refresh_and_dpapi_privacy(monkeypatch, tmp_path):
    from PySide6.QtWidgets import QApplication
    from compass import ui

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(ui.MainWindow, "refresh_devices", lambda self: None)

    app = QApplication.instance() or QApplication([])
    w = ui.MainWindow(app)
    try:
        # Default provider remains gemini_api for backwards compatibility
        assert w.current_provider() == "gemini_api"
        assert w.google_model.currentText() == "gemini-2.5-flash-lite"

        # Switch to ChatGPT Plus/Pro Subscription
        w.set_provider_mode("chatgpt_subscription")
        assert w.current_provider() == "chatgpt_subscription"
        assert w.provider_stack.currentIndex() == 1
        assert w.google_model.currentText() == "gpt-4.1-mini"
        assert not w.models_btn.isEnabled()

        # Mock official ChatGPT sign-in + model listing + streaming
        fake_session = AuthSession(
            provider="chatgpt_subscription",
            email="founder@acesintelligence.ai",
            subject="sub-99",
            client_id="client_dyn_1",
            access_token="cg_secret_access_tok",
            refresh_token="cg_secret_refresh_tok",
            id_token="id.tok.sig",
            host_id=w.host_id,
            expires_at=time.time() + 3600,
            scopes=("openid", "profile", "email", "offline_access", "resource.invoke", CHATGPT_PLAN_SCOPE),
        )
        monkeypatch.setattr(ui.ChatGPTAuthClient, "sign_in", classmethod(lambda cls, **kw: fake_session))
        monkeypatch.setattr(ui, "list_openai_models", lambda tok, **kw: ["gpt-5.4", "gpt-5.4-mini"])

        w.sign_in_chatgpt()
        assert _wait_until(app, lambda: w.chatgpt_session is not None and "models" not in w.busy and w.google_model.count() == 2)
        assert "Using ChatGPT plan" in w.chatgpt_status.text()
        assert "founder@acesintelligence.ai" in w.chatgpt_status.text()
        assert w.google_model.currentText() == "gpt-5.4-mini"
        assert w.models_btn.isEnabled()

        # Live Coach answer streams via stream_openai with silent refresh when expired
        w.chatgpt_session.expires_at = time.time() - 10  # force expired
        refreshed_session = AuthSession(
            provider="chatgpt_subscription",
            email="founder@acesintelligence.ai",
            subject="sub-99",
            client_id="client_dyn_1",
            access_token="cg_refreshed_tok",
            refresh_token="cg_refresh_2",
            id_token="id.tok.sig",
            host_id=w.host_id,
            expires_at=time.time() + 3600,
            scopes=fake_session.scopes,
        )
        monkeypatch.setattr(ui.ChatGPTAuthClient, "refresh_session", staticmethod(lambda s, **kw: refreshed_session))

        seen_tokens = []

        def fake_stream_openai(config, prompt, on_text, cancel=None, **kw):
            seen_tokens.append(config.auth_token)
            on_text("ChatGPT subscription answer.")
            return "ChatGPT subscription answer."

        monkeypatch.setattr(ui, "stream_openai", fake_stream_openai)
        w.resume.setPlainText("Aces Intelligence founder building AI copilots.")
        w.job.setPlainText("Principal AI Architect role.")
        w.question.setPlainText("Tell me about your AI architecture.")
        w.ask()
        assert _wait_until(app, lambda: len(w.answers) == 1)
        assert seen_tokens == ["cg_refreshed_tok"]
        assert w.chatgpt_session.access_token == "cg_refreshed_tok"

        # Privacy check: with Remember unchecked, ZERO tokens appear in settings.json!
        w.remember.setChecked(False)
        w.save_settings()
        raw_settings = w.config_path.read_text(encoding="utf-8")
        assert "cg_refreshed_tok" not in raw_settings
        assert "cg_refresh_2" not in raw_settings
        assert "encrypted_keys" not in raw_settings

        # With Remember checked (mocked DPAPI), OAuth session round-trips encrypted
        monkeypatch.setattr(ui, "encrypt_keys", lambda s: "ENC:" + base64.b64encode(s.encode()).decode())
        monkeypatch.setattr(ui, "decrypt_keys", lambda s: base64.b64decode(s.removeprefix("ENC:").encode()).decode())
        w.remember.setChecked(True)
        w.save_settings()
        raw_encrypted = w.config_path.read_text(encoding="utf-8")
        assert "cg_refreshed_tok" not in raw_encrypted
        assert "encrypted_keys" in raw_encrypted

        # Reload into a new MainWindow instance
        w2 = ui.MainWindow(app)
        try:
            assert w2.current_provider() == "chatgpt_subscription"
            assert w2.chatgpt_session is not None
            assert w2.chatgpt_session.access_token == "cg_refreshed_tok"
            assert "Using ChatGPT plan" in w2.chatgpt_status.text()
            # Sign out wipes session
            w2.sign_out_chatgpt()
            assert w2.chatgpt_session is None
            assert not w2.models_btn.isEnabled()
        finally:
            w2.closed = True
            w2.close()
    finally:
        w.closed = True
        w.close()


def test_ui_google_oauth_and_partnership_with_chatgpt(monkeypatch, tmp_path):
    from PySide6.QtWidgets import QApplication
    from compass import ui, partnership as part_mod

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(ui.MainWindow, "refresh_devices", lambda self: None)

    secret_file = tmp_path / "client_secret.json"
    secret_file.write_text(json.dumps({
        "installed": {
            "client_id": "999.apps.googleusercontent.com",
            "client_secret": "GOCSPX-test-secret",
            "project_id": "aces-prod-quota",
        }
    }), encoding="utf-8")

    app = QApplication.instance() or QApplication([])
    w = ui.MainWindow(app)
    try:
        # 1. Google Desktop OAuth import + sign-in + sign-out
        w.set_provider_mode("gemini_oauth")
        assert w.provider_stack.currentIndex() == 2
        assert not w.google_signin_btn.isEnabled()

        monkeypatch.setattr(w, "file_dialog", lambda **kw: str(secret_file))
        w.import_google_client_secret()
        assert w.google_oauth_client_id.text() == "999.apps.googleusercontent.com"
        assert w.google_oauth_project_id.text() == "aces-prod-quota"
        assert w.google_signin_btn.isEnabled()

        fake_google_sess = AuthSession(
            provider="google_oauth",
            email="lead@acesintelligence.ai",
            subject="g-sub-7",
            client_id="999.apps.googleusercontent.com",
            client_secret="GOCSPX-test-secret",
            project_id="aces-prod-quota",
            access_token="ya29.google_oauth_tok",
            refresh_token="1//g_refresh",
            id_token="id.g.tok",
            expires_at=time.time() + 3600,
            scopes=("openid", "email", "https://www.googleapis.com/auth/generative-language.retriever"),
        )
        monkeypatch.setattr(ui.GoogleOAuthClient, "sign_in", classmethod(lambda cls, **kw: fake_google_sess))
        monkeypatch.setattr(ui, "list_google_models", lambda key, **kw: ["gemini-2.5-flash-lite", "gemini-2.5-pro"])

        w.sign_in_google()
        assert _wait_until(app, lambda: w.google_oauth_session is not None and "models" not in w.busy and w.google_model.count() == 2)
        assert "lead@acesintelligence.ai" in w.google_oauth_status.text()
        assert "aces-prod-quota" in w.google_oauth_status.text()
        assert w.config().provider == "gemini_oauth"
        assert w.config().auth_token == "ya29.google_oauth_tok"
        assert w.config().google_project == "aces-prod-quota"

        w.sign_out_google()
        assert w.google_oauth_session is None
        assert not w.models_btn.isEnabled()

        # 2. Partnership Battlecard using ChatGPT subscription provider
        w.set_provider_mode("chatgpt_subscription")
        w.chatgpt_session = AuthSession(
            provider="chatgpt_subscription",
            email="founder@acesintelligence.ai",
            subject="sub-99",
            client_id="client_dyn_1",
            access_token="cg_tok_partnership",
            refresh_token="cg_rtok",
            id_token="id.tok",
            host_id=w.host_id,
            expires_at=time.time() + 3600,
            scopes=(CHATGPT_PLAN_SCOPE,),
        )
        w.update_ready()
        w.partnership.partner_name.setText("Northstar Cloud")
        w.partnership.partner_brief.setPlainText("Enterprise cloud systems integrator seeking AI copilot reselling.")

        captured_providers = []

        def fake_part_stream(config, prompt, on_text, cancel=None, **kw):
            captured_providers.append((config.provider, config.auth_token))
            on_text("## Executive Pitch\nAces Intelligence + Northstar Cloud battlecard.")
            return "## Executive Pitch\nAces Intelligence + Northstar Cloud battlecard."

        monkeypatch.setattr(part_mod, "_stream_for_config", lambda cfg: fake_part_stream)
        w.partnership.generate_brief()
        assert _wait_until(app, lambda: not w.partnership.busy and "Northstar Cloud battlecard" in w.partnership.brief_markdown)
        assert captured_providers == [("chatgpt_subscription", "cg_tok_partnership")]
    finally:
        w.closed = True
        w.close()
