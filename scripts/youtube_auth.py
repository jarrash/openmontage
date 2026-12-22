"""Sign in to YouTube once so `youtube_publish` can upload to your channel.

Run on a computer with a browser:

    python scripts/youtube_auth.py

It asks for your Google OAuth client (type "Desktop app"), opens Google's
consent page, and saves the sign-in to .env. Secrets are never printed. The
only permission requested is uploading videos and their thumbnails.
"""

from __future__ import annotations

import base64
import getpass
import hashlib
import os
import secrets
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import requests

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/youtube.upload"
ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


def save_env(path: Path, values: dict[str, str]) -> None:
    """Set keys in a .env file, leaving every other line as it was."""
    remaining = dict(values)
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    for index, line in enumerate(lines):
        key = line.partition("=")[0].strip()
        if key in values and "=" in line:
            lines[index] = f"{key}={values[key]}"
            remaining.pop(key, None)
    lines += [f"{key}={value}" for key, value in remaining.items()]
    if not path.exists():
        path.touch(mode=0o600)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _exchange(data: dict[str, str]) -> dict:
    try:
        response = requests.post(TOKEN_URL, data=data, timeout=30)
        body = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise SystemExit(f"Could not reach Google ({type(exc).__name__}).") from None
    if response.status_code != 200:
        reason = body.get("error_description") or body.get("error") or response.status_code
        raise SystemExit(f"Google rejected the sign-in: {reason}")
    return body


def authorize(client_id: str, client_secret: str, timeout: float = 300) -> str:
    """Run the browser sign-in and return the refresh token."""
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    answer: dict[str, str] = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass  # the request line contains the authorization code

        def do_GET(self) -> None:
            query = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
            ours = secrets.compare_digest(query.get("state", "").encode(), state.encode())
            if ours:
                answer.update(query)
            self.send_response(200 if ours else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                b"You can close this tab and return to the terminal." if ours else b"Ignored."
            )

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        redirect_uri = f"http://127.0.0.1:{server.server_port}"
        url = f"{AUTH_URL}?" + urlencode({
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": SCOPE,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "access_type": "offline",
            "prompt": "consent",
        })
        print(f"Opening Google's sign-in page. If it doesn't open, visit:\n\n{url}\n")
        webbrowser.open(url)
        deadline = time.monotonic() + timeout
        while not answer:
            server.timeout = deadline - time.monotonic()
            if server.timeout <= 0:
                raise SystemExit("Timed out waiting for the sign-in.")
            server.handle_request()

    if "code" not in answer:
        raise SystemExit(f"Sign-in was not completed: {answer.get('error', 'no code returned')}")
    token = _exchange({
        "client_id": client_id,
        "client_secret": client_secret,
        "code": answer["code"],
        "code_verifier": verifier,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    })
    if SCOPE not in token.get("scope", "").split():
        raise SystemExit("The upload permission was not granted. Run this again and allow it.")
    if not token.get("refresh_token"):
        raise SystemExit("Google did not return a lasting sign-in. Run this again.")
    return token["refresh_token"]


def main() -> None:
    client_id = os.environ.get("YOUTUBE_CLIENT_ID") or input("OAuth client ID: ")
    client_secret = os.environ.get("YOUTUBE_CLIENT_SECRET") or getpass.getpass(
        "OAuth client secret (hidden): "
    )
    client_id, client_secret = client_id.strip(), client_secret.strip()
    if not client_id or not client_secret:
        raise SystemExit("Both the client ID and the client secret are required.")
    refresh_token = authorize(client_id, client_secret)
    save_env(ENV_PATH, {
        "YOUTUBE_CLIENT_ID": client_id,
        "YOUTUBE_CLIENT_SECRET": client_secret,
        "YOUTUBE_REFRESH_TOKEN": refresh_token,
    })
    print(f"Signed in. Saved to {ENV_PATH}.")


if __name__ == "__main__":
    main()
