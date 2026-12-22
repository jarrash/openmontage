"""youtube_publish against a loopback server speaking YouTube's upload protocol."""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from schemas.artifacts import validate_artifact
from tools.base_tool import ToolStatus
from tools.publishers import youtube_publish as module
from tools.publishers.youtube_publish import YouTubePublish

VIDEO = bytes(range(256)) * 4096  # 1 MiB
SECRETS = ("client-secret", "refresh-secret", "access-secret", "session-secret")


class FakeYouTube:
    def __init__(self):
        self.received = b""
        self.metadata = None
        self.sessions = 0
        self.thumbnail = None
        self.token_error = None
        self.start_error = None
        self.faults = []  # consumed one per upload PUT
        self.returned_privacy = None
        self.thumbnail_status = 200

    def video(self):
        privacy = self.returned_privacy or self.metadata["status"]["privacyStatus"]
        return {"id": "abc123", "status": {"privacyStatus": privacy}}


@pytest.fixture
def youtube(monkeypatch):
    state = FakeYouTube()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, body=None, headers=None):
            raw = json.dumps(body).encode() if body is not None else b""
            self.send_response(status)
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            url = urlsplit(self.path)
            if url.path == "/token":
                form = parse_qs(body.decode())
                assert form["grant_type"] == ["refresh_token"]
                if state.token_error:
                    return self.reply(400, {"error": state.token_error})
                return self.reply(200, {"access_token": "access-secret"})
            assert self.headers["Authorization"] == "Bearer access-secret"
            if url.path == "/videos":
                if state.start_error:
                    status, message = state.start_error
                    return self.reply(status, {"error": {"message": message}})
                assert parse_qs(url.query)["part"] == ["snippet,status"]
                assert int(self.headers["X-Upload-Content-Length"]) == len(VIDEO)
                state.sessions += 1
                state.metadata = json.loads(body)
                return self.reply(200, headers={
                    "Location": f"http://127.0.0.1:{self.server.server_port}/up?upload_id=session-secret"
                })
            assert url.path == "/thumbnail"
            assert parse_qs(url.query)["videoId"] == ["abc123"]
            state.thumbnail = body
            self.reply(state.thumbnail_status, {"error": {"message": "not permitted"}})

        def progress(self):
            headers = {}
            if state.received:
                headers["Range"] = f"bytes=0-{len(state.received) - 1}"
            self.reply(308, headers=headers)

        def do_PUT(self):
            if self.headers["Content-Range"].startswith("bytes */"):
                if len(state.received) == len(VIDEO):
                    return self.reply(201, state.video())
                return self.progress()
            first, last, total = map(
                int, re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", self.headers["Content-Range"]).groups()
            )
            assert (first, last, total) == (len(state.received), len(VIDEO) - 1, len(VIDEO))
            fault = state.faults.pop(0) if state.faults else None
            if fault == "drop_midway":
                state.received += self.rfile.read(400_000)
                self.close_connection = True
                self.connection.close()
                return
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if fault == "expired":
                return self.reply(404, {"error": {"message": "gone"}})
            if fault == 503:
                return self.reply(503)
            state.received += body
            if fault == "lost_response":
                self.close_connection = True
                self.connection.close()
                return
            self.reply(201, state.video())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(module, "TOKEN_URL", f"{base}/token")
    monkeypatch.setattr(module, "UPLOAD_URL", f"{base}/videos")
    monkeypatch.setattr(module, "THUMBNAIL_URL", f"{base}/thumbnail")
    monkeypatch.setattr(module, "_sleep", lambda seconds: None)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("YOUTUBE_CLIENT_ID", "client")
    monkeypatch.setenv("YOUTUBE_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("YOUTUBE_REFRESH_TOKEN", "refresh-secret")
    yield state
    server.shutdown()
    server.server_close()


@pytest.fixture
def inputs(tmp_path):
    video = tmp_path / "final.mp4"
    video.write_bytes(VIDEO)
    return {
        "video_path": str(video),
        "title": "Vector databases explained",
        "description": "What they are.",
        "tags": ["vector db", "ai"],
        "hashtags": ["#ai", "databases"],
        "chapters": [
            {"start_seconds": 0, "title": "Intro"},
            {"start_seconds": 75, "title": "How it works"},
        ],
        "made_for_kids": False,
        "contains_synthetic_media": True,
    }


def test_upload_is_private_by_default_and_logged(youtube, inputs):
    result = YouTubePublish().execute(inputs)

    assert result.success, result.error
    assert youtube.received == VIDEO
    assert youtube.metadata["status"] == {
        "privacyStatus": "private",
        "selfDeclaredMadeForKids": False,
        "containsSyntheticMedia": True,
    }
    assert youtube.metadata["snippet"] == {
        "title": "Vector databases explained",
        "description": "What they are.\n\n0:00 - Intro\n1:15 - How it works\n\n#ai #databases",
        "tags": ["vector db", "ai"],
        "categoryId": "22",
    }
    log = result.data["publish_log"]
    validate_artifact("publish_log", log)
    [entry] = log["entries"]
    assert (entry["platform"], entry["status"], entry["visibility"]) == (
        "youtube", "published", "private",
    )
    assert entry["url"] == "https://www.youtube.com/watch?v=abc123"
    assert result.data["warnings"] == []


@pytest.mark.parametrize("fault", ["drop_midway", 503, "lost_response"])
def test_interrupted_upload_resumes_without_a_second_video(youtube, inputs, fault):
    youtube.faults = [fault]

    result = YouTubePublish().execute(inputs)

    assert result.success, result.error
    assert youtube.received == VIDEO
    assert youtube.sessions == 1


def test_giving_up_warns_before_a_retry_could_duplicate(youtube, inputs):
    youtube.faults = [503] * 50

    result = YouTubePublish().execute(inputs)

    assert not result.success
    assert "YouTube Studio" in result.error
    assert youtube.sessions == 1
    [entry] = result.data["publish_log"]["entries"]
    validate_artifact("publish_log", result.data["publish_log"])
    assert entry["status"] == "failed"


def test_expired_session_is_not_silently_restarted(youtube, inputs):
    youtube.faults = ["expired"]
    result = YouTubePublish().execute(inputs)
    assert not result.success and "YouTube Studio" in result.error
    assert youtube.sessions == 1


def test_api_rejection_is_reported(youtube, inputs):
    youtube.start_error = (403, "The user has exceeded the number of videos")
    result = YouTubePublish().execute(inputs)
    assert not result.success
    assert "exceeded the number of videos" in result.error


def test_expired_sign_in_says_how_to_fix_it(youtube, inputs):
    youtube.token_error = "invalid_grant"
    result = YouTubePublish().execute(inputs)
    assert not result.success
    assert "scripts/youtube_auth.py" in result.error
    assert youtube.sessions == 0


def test_errors_never_contain_secrets(youtube, inputs):
    outcomes = []
    youtube.faults = [503] * 50
    outcomes.append(YouTubePublish().execute(inputs))
    youtube.token_error = "invalid_grant"
    outcomes.append(YouTubePublish().execute(inputs))
    for outcome in outcomes:
        text = f"{outcome.error} {outcome.data}"
        assert not any(secret in text for secret in SECRETS)


def test_different_visibility_from_youtube_is_logged_and_flagged(youtube, inputs):
    youtube.returned_privacy = "private"
    result = YouTubePublish().execute({**inputs, "visibility": "public"})
    assert result.success
    assert result.data["publish_log"]["entries"][0]["visibility"] == "private"
    assert "public" in result.data["warnings"][0]


def test_thumbnail_is_uploaded(youtube, inputs, tmp_path):
    thumbnail = tmp_path / "thumb.png"
    thumbnail.write_bytes(b"png-bytes")
    result = YouTubePublish().execute({**inputs, "thumbnail_path": str(thumbnail)})
    assert result.success and result.data["warnings"] == []
    assert youtube.thumbnail == b"png-bytes"


def test_thumbnail_failure_does_not_report_the_video_as_failed(youtube, inputs, tmp_path):
    youtube.thumbnail_status = 403
    thumbnail = tmp_path / "thumb.jpg"
    thumbnail.write_bytes(b"jpg-bytes")
    result = YouTubePublish().execute({**inputs, "thumbnail_path": str(thumbnail)})
    assert result.success
    assert "not permitted" in result.data["warnings"][0]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"title": "x" * 101}, "100"),
        ({"title": "a < b"}, "<"),
        ({"title": "  "}, "title"),
        ({"description": "x" * 5000}, "5000"),  # chapters push it over
        ({"description": "a > b"}, "<"),
        ({"tags": ["two words"] * 42}, "500"),  # 42 * 11 + 41 separators = 503
        ({"visibility": "Public"}, "visibility"),
        ({"made_for_kids": None}, "made_for_kids"),
        ({"contains_synthetic_media": "no"}, "contains_synthetic_media"),
        ({"video_path": "missing.mp4"}, "not found"),
        ({"thumbnail_path": "missing.png"}, "not found"),
    ],
)
def test_invalid_input_never_reaches_youtube(youtube, inputs, change, message):
    result = YouTubePublish().execute({**inputs, **change})
    assert not result.success
    assert message in result.error
    assert youtube.sessions == 0


@pytest.mark.parametrize("field", ["made_for_kids", "contains_synthetic_media"])
def test_declarations_must_be_made_explicitly(youtube, inputs, field):
    del inputs[field]
    result = YouTubePublish().execute(inputs)
    assert not result.success and field in result.error
    assert youtube.sessions == 0


def test_empty_video_is_rejected(youtube, inputs, tmp_path):
    (tmp_path / "final.mp4").write_bytes(b"")
    result = YouTubePublish().execute(inputs)
    assert not result.success and "empty" in result.error


def test_dry_run_shows_the_request_without_credentials_or_upload(youtube, inputs, monkeypatch):
    monkeypatch.delenv("YOUTUBE_REFRESH_TOKEN")
    result = YouTubePublish().execute({**inputs, "dry_run": True})
    assert result.success
    assert result.data["request"]["status"]["privacyStatus"] == "private"
    assert "publish_log" not in result.data
    assert youtube.sessions == 0


def test_status_follows_credentials(youtube, inputs, monkeypatch):
    assert YouTubePublish().get_status() == ToolStatus.AVAILABLE
    monkeypatch.setenv("YOUTUBE_REFRESH_TOKEN", " ")
    assert YouTubePublish().get_status() == ToolStatus.UNAVAILABLE
    result = YouTubePublish().execute(inputs)
    assert not result.success and "scripts/youtube_auth.py" in result.error
