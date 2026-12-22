"""The sign-in helper must store credentials without exposing or losing any."""

from __future__ import annotations

import base64
import hashlib
import threading
import urllib.request
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

from scripts import youtube_auth


def test_save_env_replaces_only_its_own_keys(tmp_path):
    env = tmp_path / ".env"
    env.write_text("# note\nFAL_KEY=keep\nYOUTUBE_REFRESH_TOKEN=\nOTHER=1", encoding="utf-8")

    youtube_auth.save_env(env, {"YOUTUBE_CLIENT_ID": "id", "YOUTUBE_REFRESH_TOKEN": "new"})

    assert env.read_text(encoding="utf-8") == (
        "# note\nFAL_KEY=keep\nYOUTUBE_REFRESH_TOKEN=new\nOTHER=1\nYOUTUBE_CLIENT_ID=id\n"
    )


def test_new_env_file_is_private(tmp_path):
    env = tmp_path / ".env"
    youtube_auth.save_env(env, {"YOUTUBE_REFRESH_TOKEN": "t"})
    assert env.stat().st_mode & 0o077 == 0


def sign_in(monkeypatch, make_callback, scope=youtube_auth.SCOPE):
    """Drive authorize() with a fake browser and token endpoint."""
    seen = {}

    def browse(url):
        query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        seen["auth"] = query

        def visit():
            try:
                urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                    f"{query['redirect_uri']}/?{make_callback(query)}", timeout=5
                ).read()
            except HTTPError:
                pass

        threading.Thread(target=visit, daemon=True).start()
        return True

    def exchange(data):
        seen["token"] = data
        return {"refresh_token": "refresh-secret", "scope": scope}

    monkeypatch.setattr(youtube_auth.webbrowser, "open", browse)
    monkeypatch.setattr(youtube_auth, "_exchange", exchange)
    return seen, lambda: youtube_auth.authorize("id", "secret", timeout=5)


def test_sign_in_uses_pkce_and_minimal_scope(monkeypatch, capsys):
    seen, run = sign_in(monkeypatch, lambda q: f"code=abc&state={q['state']}")

    assert run() == "refresh-secret"

    assert seen["auth"]["scope"] == "https://www.googleapis.com/auth/youtube.upload"
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(seen["token"]["code_verifier"].encode()).digest()
    ).rstrip(b"=").decode()
    assert seen["auth"]["code_challenge"] == challenge
    assert seen["token"]["redirect_uri"] == seen["auth"]["redirect_uri"]
    assert "refresh-secret" not in capsys.readouterr().out


def test_callback_with_wrong_state_is_ignored(monkeypatch):
    seen, _ = sign_in(monkeypatch, lambda q: "code=evil&state=wrong")
    with pytest.raises(SystemExit, match="Timed out"):
        youtube_auth.authorize("id", "secret", timeout=0.5)
    assert "token" not in seen


def test_denied_sign_in_stops(monkeypatch):
    _, run = sign_in(monkeypatch, lambda q: f"error=access_denied&state={q['state']}")
    with pytest.raises(SystemExit, match="access_denied"):
        run()


def test_missing_upload_permission_stops(monkeypatch):
    _, run = sign_in(monkeypatch, lambda q: f"code=abc&state={q['state']}", scope="openid")
    with pytest.raises(SystemExit, match="upload permission"):
        run()
