"""YouTube uploader — the first networked PUBLISH-tier tool.

Uploads a finished render with its metadata through YouTube's resumable upload
protocol. Publishing is hard to take back, so the tool is deliberately strict:

- visibility defaults to private (YouTube's own API default is public);
- the made-for-kids and synthetic-media declarations have no default, because
  they are the channel owner's legal/policy statements to make;
- an interrupted upload is resumed in its own session, never restarted, so a
  retry can't create a second copy of the video.
"""

from __future__ import annotations

import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import requests

from schemas.artifacts import validate_artifact
from tools.base_tool import (
    BaseTool,
    Determinism,
    ExecutionMode,
    ResourceProfile,
    ToolResult,
    ToolRuntime,
    ToolStability,
    ToolTier,
)
from tools.publishers.export_bundle import ExportBundle

TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
THUMBNAIL_URL = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"

_CREDENTIALS = ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN")
_SIGN_IN = "Run `python scripts/youtube_auth.py` to sign in to YouTube."

_MAX_TITLE = 100
_MAX_DESCRIPTION = 5000
_MAX_TAGS = 500
_MAX_VIDEO_BYTES = 256 * 1024**3
_MAX_THUMBNAIL_BYTES = 50 * 1024**2
_THUMBNAIL_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}

_TIMEOUT = (30, 300)  # connect, read
_MAX_STALLED_ATTEMPTS = 6  # consecutive attempts without any new bytes accepted
_RETRYABLE = {500, 502, 503, 504}

_sleep = time.sleep


class PublishError(Exception):
    """A failure whose message is safe and useful to show to the user."""


class _Interrupted(Exception):
    """A transient failure; the upload session can be resumed."""


class YouTubePublish(BaseTool):
    name = "youtube_publish"
    version = "0.1.0"
    tier = ToolTier.PUBLISH
    capability = "publish"
    provider = "youtube"
    stability = ToolStability.BETA
    execution_mode = ExecutionMode.SYNC
    determinism = Determinism.STOCHASTIC
    runtime = ToolRuntime.API

    dependencies = [f"env:{name}" for name in _CREDENTIALS]
    install_instructions = (
        "Create a Google OAuth client of type 'Desktop app' with the YouTube Data API v3 "
        f"enabled (see docs/PROVIDERS.md, YouTube). {_SIGN_IN}"
    )

    agent_skills: list[str] = []

    capabilities = ["upload_video", "set_thumbnail", "write_publish_log"]
    supports = {"local_offline": False, "free": True, "uploads": True, "dry_run": True}
    best_for = ["uploading an approved final render to the user's own YouTube channel"]
    not_good_for = [
        "unapproved renders (uploads are visible outside this machine)",
        "caption tracks, playlists, or scheduled publishing (not supported)",
    ]
    fallback_tools = ["export_bundle"]

    input_schema = {
        "type": "object",
        "required": ["video_path", "title", "made_for_kids", "contains_synthetic_media"],
        "properties": {
            "video_path": {"type": "string", "description": "Path to the approved final render."},
            "title": {"type": "string", "description": "At most 100 characters, no < or >."},
            "description": {
                "type": "string",
                "description": "Chapters and hashtags are appended; 5000 characters in total.",
            },
            "tags": {"type": "array", "items": {"type": "string"}},
            "hashtags": {"type": "array", "items": {"type": "string"}},
            "chapters": {
                "type": "array",
                "items": {"type": "object"},
                "description": "Either {start_seconds, title} or {time, label}.",
            },
            "category_id": {
                "type": "string",
                "description": "YouTube category id. Defaults to 22 (People & Blogs).",
            },
            "thumbnail_path": {"type": "string", "description": "JPEG or PNG, up to 50 MB."},
            "visibility": {
                "type": "string",
                "enum": ["private", "unlisted", "public"],
                "default": "private",
            },
            "made_for_kids": {
                "type": "boolean",
                "description": "The channel owner's audience declaration. Ask; never assume.",
            },
            "contains_synthetic_media": {
                "type": "boolean",
                "description": (
                    "Whether the video has realistic altered or AI-generated content. "
                    "Confirm with the channel owner; never assume."
                ),
            },
            "dry_run": {
                "type": "boolean",
                "description": "Validate and return what would be sent, without uploading.",
            },
        },
    }
    output_schema = {
        "type": "object",
        "properties": {
            "publish_log": {"type": "object"},
            "video_id": {"type": "string"},
            "url": {"type": "string"},
            "warnings": {"type": "array", "items": {"type": "string"}},
        },
    }

    resource_profile = ResourceProfile(
        cpu_cores=1, ram_mb=128, vram_mb=0, disk_mb=0, network_required=True
    )
    side_effects = ["uploads the video to the signed-in YouTube channel"]
    user_visible_verification = [
        "Open the returned URL and check the video, title, visibility, and thumbnail",
    ]

    def execute(self, inputs: dict[str, Any]) -> ToolResult:
        try:
            video, thumbnail = self._check_files(inputs)
            request = self._build_request(inputs)
            if inputs.get("dry_run"):
                return ToolResult(
                    success=True,
                    data={"dry_run": True, "request": request, "video_path": str(video)},
                )
            missing = [n for n in _CREDENTIALS if not os.environ.get(n, "").strip()]
            if missing:
                raise PublishError(f"Not signed in ({', '.join(missing)} not set). {_SIGN_IN}")
        except PublishError as exc:
            return ToolResult(success=False, error=str(exc))

        try:
            uploaded = self._upload(video, request)
        except PublishError as exc:
            return ToolResult(
                success=False,
                error=str(exc),
                data={"publish_log": self._log(inputs, request, status="failed", error=str(exc))},
            )

        # The video exists from here on. Report success whatever happens next,
        # or the caller would retry and upload it twice.
        warnings: list[str] = []
        requested = request["status"]["privacyStatus"]
        visibility = (uploaded.get("status") or {}).get("privacyStatus") or requested
        if visibility != requested:
            warnings.append(
                f"Requested {requested} visibility, but YouTube set the video to {visibility}."
            )
        if thumbnail:
            try:
                self._set_thumbnail(uploaded["id"], thumbnail)
            except (PublishError, _Interrupted) as exc:
                warnings.append(f"The video is uploaded, but its thumbnail was not set: {exc}")

        url = f"https://www.youtube.com/watch?v={uploaded['id']}"
        return ToolResult(
            success=True,
            data={
                "publish_log": self._log(
                    inputs, request, status="published", visibility=visibility,
                    video_id=uploaded["id"], url=url,
                ),
                "video_id": uploaded["id"],
                "url": url,
                "warnings": warnings,
            },
        )

    # ---- Validation ----

    @staticmethod
    def _check_files(inputs: dict[str, Any]) -> tuple[Path, Optional[Path]]:
        video = Path(inputs.get("video_path") or "").expanduser()
        if not video.is_file():
            raise PublishError(f"video_path not found: {video}")
        size = video.stat().st_size
        if not size:
            raise PublishError(f"video_path is empty: {video}")
        if size > _MAX_VIDEO_BYTES:
            raise PublishError("video_path is larger than YouTube's 256 GiB limit")

        if not inputs.get("thumbnail_path"):
            return video, None
        thumbnail = Path(inputs["thumbnail_path"]).expanduser()
        if not thumbnail.is_file():
            raise PublishError(f"thumbnail_path not found: {thumbnail}")
        if thumbnail.suffix.lower() not in _THUMBNAIL_TYPES:
            raise PublishError("thumbnail_path must be a JPEG or PNG file")
        if thumbnail.stat().st_size > _MAX_THUMBNAIL_BYTES:
            raise PublishError("thumbnail_path is larger than YouTube's 50 MB limit")
        return video, thumbnail

    @staticmethod
    def _build_request(inputs: dict[str, Any]) -> dict[str, Any]:
        for field in ("made_for_kids", "contains_synthetic_media"):
            if not isinstance(inputs.get(field), bool):
                raise PublishError(
                    f"{field} must be true or false; ask the channel owner to declare it"
                )
        visibility = inputs.get("visibility", "private")
        if visibility not in ("private", "unlisted", "public"):
            raise PublishError("visibility must be private, unlisted, or public")

        title = (inputs.get("title") or "").strip()
        if not title:
            raise PublishError("title is required")
        if len(title) > _MAX_TITLE:
            raise PublishError(f"title has {len(title)} characters; YouTube allows {_MAX_TITLE}")

        hashtags = " ".join(f"#{tag.lstrip('#')}" for tag in inputs.get("hashtags") or [])
        chapters = "\n".join(ExportBundle()._chapter_lines(inputs.get("chapters") or []))
        description = "\n\n".join(
            part for part in (inputs.get("description"), chapters, hashtags) if part
        )
        if len(description) > _MAX_DESCRIPTION:
            raise PublishError(
                f"description with chapters and hashtags has {len(description)} characters; "
                f"YouTube allows {_MAX_DESCRIPTION}"
            )
        for field, text in (("title", title), ("description", description)):
            if "<" in text or ">" in text:
                raise PublishError(f"YouTube does not allow < or > in the {field}")

        tags = inputs.get("tags") or []
        # Separators count, and tags with spaces count as if wrapped in quotes.
        length = sum(len(t) + (2 if " " in t else 0) for t in tags) + max(len(tags) - 1, 0)
        if length > _MAX_TAGS:
            raise PublishError(f"tags total {length} characters; YouTube allows {_MAX_TAGS}")

        return {
            "snippet": {
                "title": title,
                "description": description,
                "tags": tags,
                "categoryId": inputs.get("category_id") or "22",
            },
            "status": {
                "privacyStatus": visibility,
                "selfDeclaredMadeForKids": inputs["made_for_kids"],
                "containsSyntheticMedia": inputs["contains_synthetic_media"],
            },
        }

    @staticmethod
    def _log(inputs: dict[str, Any], request: dict[str, Any], **entry: Any) -> dict[str, Any]:
        log = {
            "version": "1.0",
            "entries": [
                {
                    "platform": "youtube",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "metadata_used": {
                        "title": request["snippet"]["title"],
                        "description": request["snippet"]["description"],
                        "hashtags": inputs.get("hashtags") or [],
                        "chapters": inputs.get("chapters") or [],
                    },
                    **entry,
                }
            ],
        }
        validate_artifact("publish_log", log)
        return log

    # ---- Network ----
    # requests' own exception text can include the upload session URL, which
    # grants access to the upload, so only the exception type is ever surfaced.

    @staticmethod
    def _send(method: str, url: str, **kwargs: Any) -> requests.Response:
        try:
            response = requests.request(
                method, url, timeout=_TIMEOUT, allow_redirects=False, **kwargs
            )
        except requests.RequestException as exc:
            raise _Interrupted(f"connection problem ({type(exc).__name__})") from None
        if response.status_code in _RETRYABLE:
            raise _Interrupted(f"YouTube returned HTTP {response.status_code}")
        return response

    @staticmethod
    def _reject(response: requests.Response, action: str) -> PublishError:
        try:
            detail = response.json()["error"]["message"]
        except (ValueError, KeyError, TypeError):
            detail = "no details given"
        return PublishError(f"{action} failed (HTTP {response.status_code}): {detail}")

    def _headers(self) -> dict[str, str]:
        """Authorize with a fresh token; long uploads outlive a single one."""
        client_id, client_secret, refresh_token = (os.environ[n].strip() for n in _CREDENTIALS)
        response = self._send(
            "POST",
            TOKEN_URL,
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code == 200 and body.get("access_token"):
            return {"Authorization": f"Bearer {body['access_token']}"}
        if body.get("error") == "invalid_grant":
            raise PublishError(
                f"The YouTube sign-in has expired or was revoked. {_SIGN_IN} Sign-ins last 7 "
                "days while the Google app's publishing status is 'Testing'."
            )
        raise PublishError(
            f"Google rejected the sign-in ({body.get('error') or response.status_code}). {_SIGN_IN}"
        )

    def _upload(self, video: Path, request: dict[str, Any]) -> dict[str, Any]:
        total = video.stat().st_size
        try:
            response = self._send(
                "POST",
                UPLOAD_URL,
                params={"uploadType": "resumable", "part": "snippet,status"},
                headers={
                    **self._headers(),
                    "X-Upload-Content-Length": str(total),
                    "X-Upload-Content-Type": "video/*",
                },
                json=request,
            )
        except _Interrupted as exc:
            raise PublishError(f"Could not start the upload: {exc}. Nothing was uploaded.") from None
        session = response.headers.get("Location")
        if response.status_code != 200 or not session:
            raise self._reject(response, "Starting the upload")

        try:
            return self._transfer(video, total, session)
        except PublishError as exc:
            raise PublishError(
                f"{exc} Check YouTube Studio before trying again, so the video isn't uploaded twice."
            ) from None

    def _transfer(self, video: Path, total: int, session: str) -> dict[str, Any]:
        """Send the file, resuming from what YouTube has after interruptions."""
        offset = 0
        stalled = 0
        resuming = False
        while True:
            try:
                if resuming:
                    response = self._send(
                        "PUT",
                        session,
                        headers={**self._headers(), "Content-Range": f"bytes */{total}"},
                        data=b"",
                    )
                    if response.status_code == 308:
                        accepted = self._accepted_bytes(response)
                        if accepted > offset:
                            stalled = 0
                        offset = accepted
                if not resuming or response.status_code == 308:
                    with video.open("rb") as body:
                        body.seek(offset)
                        response = self._send(
                            "PUT",
                            session,
                            headers={
                                **self._headers(),
                                "Content-Type": "video/*",
                                "Content-Range": f"bytes {offset}-{total - 1}/{total}",
                            },
                            data=body,
                        )
                if response.status_code in (200, 201):
                    try:
                        uploaded = response.json()
                    except ValueError:
                        uploaded = {}
                    if not uploaded.get("id"):
                        raise PublishError("YouTube accepted the upload but returned no video id.")
                    return uploaded
                if response.status_code != 308:
                    raise self._reject(response, "The upload")
                raise _Interrupted("YouTube received only part of the file")
            except _Interrupted as exc:
                stalled += 1
                if stalled >= _MAX_STALLED_ATTEMPTS:
                    raise PublishError(f"The upload kept failing: {exc}.") from None
                resuming = True
                _sleep(2**stalled)

    @staticmethod
    def _accepted_bytes(response: requests.Response) -> int:
        match = re.search(r"-(\d+)$", response.headers.get("Range", ""))
        return int(match.group(1)) + 1 if match else 0

    def _set_thumbnail(self, video_id: str, thumbnail: Path) -> None:
        response = self._send(
            "POST",
            THUMBNAIL_URL,
            params={"videoId": video_id, "uploadType": "media"},
            headers={
                **self._headers(),
                "Content-Type": _THUMBNAIL_TYPES[thumbnail.suffix.lower()],
            },
            data=thumbnail.read_bytes(),
        )
        if response.status_code != 200:
            raise self._reject(response, "Setting the thumbnail")
