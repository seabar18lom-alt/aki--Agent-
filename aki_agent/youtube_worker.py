"""YouTube Data API v3 연동 모듈 (안전 가드 + 승인 게이트 + 중복 업로드 원장 + 페이지네이션)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aki_agent.approval import ApprovalQueue, PendingAction

DEFAULT_EXPECTED_CHANNEL_ID = "UC0ddYeG_lC9uwZ_mRhClB-g"
DEFAULT_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]


class YouTubeSafetyError(RuntimeError):
    """채널 ID 불일치, 중복 업로드, 안전 정책 위반, API 오류 안내."""


def format_youtube_error(exc: Exception) -> str:
    """YouTube API / 네트워크 예외를 사용자 친화적인 한국어 메시지로 변환한다."""
    status = getattr(getattr(exc, "resp", None), "status", None)
    text = str(exc)
    if status == 403 or "insufficientPermissions" in text or "forbidden" in text.lower():
        return (
            "YouTube API 권한 오류(403): 기존 token.json에 youtube.force-ssl 권한이 없거나 "
            "일일 할당량이 초과되었을 수 있습니다. token.json 삭제 후 재로그인하거나 할당량을 확인하세요."
        )
    if status == 401 or "invalid_grant" in text.lower() or "token expired" in text.lower():
        return (
            "YouTube OAuth 인증 만료(401/invalid_grant): 테스트 앱의 7일 refresh_token 만료일 수 있습니다. "
            "token.json 삭제 후 다시 로그인하고, OAuth 동의 화면의 '프로덕션 게시'를 확인하세요."
        )
    if isinstance(exc, FileNotFoundError):
        return f"파일을 찾을 수 없습니다: {exc}"
    if isinstance(exc, (ConnectionError, TimeoutError, OSError)):
        return f"네트워크 연결 오류로 YouTube 요청이 중단되었습니다: {exc}"
    return f"YouTube 작업 오류: {text}"


def compute_sha256(file_path: Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with file_path.open("rb") as f:
        while chunk := f.read(chunk_size):
            h.update(chunk)
    return h.hexdigest()


class UploadLedger:
    """upload_ledger.json 기반 중복 업로드 방지 원장."""

    def __init__(self, ledger_path: Path) -> None:
        self.ledger_path = Path(ledger_path)

    def _load(self) -> dict[str, Any]:
        if not self.ledger_path.exists():
            return {"uploads": []}
        try:
            data = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise YouTubeSafetyError(f"upload_ledger.json 손상: {exc}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("uploads"), list):
            raise YouTubeSafetyError("upload_ledger.json 구조가 올바르지 않습니다.")
        return data

    def _save(self, data: dict[str, Any]) -> None:
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.ledger_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.ledger_path)

    def is_duplicate(self, sha256_hash: str) -> dict[str, Any] | None:
        for entry in self._load()["uploads"]:
            if entry.get("sha256") == sha256_hash:
                return entry
        return None

    def record_upload(
        self,
        sha256_hash: str,
        video_id: str,
        title: str,
        file_name: str,
        privacy_status: str,
        channel_id: str,
    ) -> dict[str, Any]:
        data = self._load()
        entry = {
            "sha256": sha256_hash,
            "video_id": video_id,
            "title": title,
            "file_name": file_name,
            "privacy_status": privacy_status,
            "channel_id": channel_id,
            "uploaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        data["uploads"].append(entry)
        self._save(data)
        return entry

    def list_uploads(self) -> list[dict[str, Any]]:
        return list(self._load()["uploads"])


def build_upload_body(
    title: str,
    description: str,
    tags: list[str] | None = None,
    category_id: str = "10",
    privacy_status: str = "private",
    made_for_kids: bool = False,
) -> dict[str, Any]:
    """업로드 메타데이터 생성. 기본값 private, not made for kids 고정."""
    privacy = str(privacy_status or "private").strip().lower()
    if privacy not in ("private", "unlisted", "public"):
        raise YouTubeSafetyError(f"허용되지 않은 공개 상태: {privacy}")
    if made_for_kids:
        raise YouTubeSafetyError("안전 정책: selfDeclaredMadeForKids는 항상 false여야 합니다.")

    return {
        "snippet": {
            "title": title.strip(),
            "description": description.strip(),
            "tags": list(tags or []),
            "categoryId": str(category_id),
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
        },
    }


@dataclass(slots=True)
class CommentItem:
    comment_id: str
    video_id: str
    author: str
    text: str
    published_at: str


class YouTubeWorker:
    """승인 게이트와 채널 ID 검증이 강제된 YouTube Data API v3 워커."""

    def __init__(
        self,
        yt_cfg: dict[str, Any],
        ledger: UploadLedger,
        approval_queue: ApprovalQueue,
        client_secrets_file: Path,
        token_file: Path,
        service: Any | None = None,
        media_factory: Any | None = None,
    ) -> None:
        self.cfg = yt_cfg
        self.ledger = ledger
        self.approval_queue = approval_queue
        self.client_secrets_file = Path(client_secrets_file)
        self.token_file = Path(token_file)
        self._service = service
        self._media_factory = media_factory

    @property
    def expected_channel_id(self) -> str:
        return str(self.cfg.get("expected_channel_id", DEFAULT_EXPECTED_CHANNEL_ID)).strip()

    @property
    def scopes(self) -> list[str]:
        return list(self.cfg.get("scopes", DEFAULT_SCOPES))

    def _get_service(self) -> Any:
        if self._service is not None:
            return self._service

        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build

        creds = None
        if self.token_file.exists():
            creds = Credentials.from_authorized_user_file(str(self.token_file), self.scopes)
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                if not self.client_secrets_file.exists():
                    raise FileNotFoundError(
                        f"OAuth 클라이언트 파일이 없습니다: {self.client_secrets_file}. README.md의 설정 안내를 확인하세요."
                    )
                flow = InstalledAppFlow.from_client_secrets_file(
                    str(self.client_secrets_file), self.scopes
                )
                creds = flow.run_local_server(port=0)
            self.token_file.parent.mkdir(parents=True, exist_ok=True)
            self.token_file.write_text(creds.to_json(), encoding="utf-8")

        self._service = build("youtube", "v3", credentials=creds)
        return self._service

    def verify_channel_id(self) -> str:
        """인증된 계정의 실제 채널 ID가 설정된 expected_channel_id와 일치하는지 검증한다."""
        service = self._get_service()
        resp = service.channels().list(part="id,snippet", mine=True).execute()
        items = resp.get("items") or []
        if not items:
            raise YouTubeSafetyError("인증된 Google 계정에서 YouTube 채널을 찾을 수 없습니다.")
        actual_id = str(items[0].get("id", "")).strip()
        if actual_id != self.expected_channel_id:
            raise YouTubeSafetyError(
                f"채널 ID 불일치로 작업을 중단합니다! (기대: {self.expected_channel_id}, 실제: {actual_id})"
            )
        return actual_id

    def queue_upload(
        self,
        video_path: Path,
        title: str,
        description: str,
        tags: list[str] | None = None,
        privacy_status: str | None = None,
        category_id: str | None = None,
    ) -> PendingAction:
        """업로드 전 중복 해시를 검사하고, 바로 업로드하지 않고 승인 큐에 등록한다."""
        video_path = Path(video_path).expanduser().resolve()
        if not video_path.exists():
            raise FileNotFoundError(f"업로드할 영상 파일이 없습니다: {video_path}")

        sha = compute_sha256(video_path)
        dup = self.ledger.is_duplicate(sha)
        if dup is not None:
            raise YouTubeSafetyError(
                f"중복 업로드 차단: 이미 업로드된 파일입니다 (video_id={dup.get('video_id')}, title={dup.get('title')})."
            )

        privacy = str(privacy_status or self.cfg.get("default_privacy_status", "private")).strip().lower()
        cat_id = str(category_id or self.cfg.get("default_category_id", "10"))
        body = build_upload_body(
            title=title,
            description=description,
            tags=tags,
            category_id=cat_id,
            privacy_status=privacy,
            made_for_kids=False,
        )
        return self.approval_queue.enqueue(
            action_type="youtube_upload",
            summary=f"YouTube 업로드 [{privacy}]: {title} ({video_path.name})",
            payload={
                "video_path": str(video_path),
                "sha256": sha,
                "body": body,
                "expected_channel_id": self.expected_channel_id,
            },
        )

    def _build_media(self, video_path: Path) -> Any:
        if self._media_factory is not None:
            return self._media_factory(video_path)
        from googleapiclient.http import MediaFileUpload

        return MediaFileUpload(str(video_path), chunksize=8 * 1024 * 1024, resumable=True)

    def execute_approved_upload(self, action_id: str) -> PendingAction:
        """승인/재시도 가능 업로드 항목만 채널 ID 검증 및 중복 체크 후 리줌 업로드한다."""

        def _do_upload(action: PendingAction) -> dict[str, Any]:
            if action.action_type != "youtube_upload":
                raise YouTubeSafetyError(f"업로드 작업이 아닙니다: {action.action_type}")
            payload = action.payload
            video_path = Path(payload["video_path"])
            sha = str(payload["sha256"])
            body = payload["body"]

            dup = self.ledger.is_duplicate(sha)
            if dup is not None:
                raise YouTubeSafetyError(f"중복 업로드 차단 (video_id={dup.get('video_id')}).")
            if body.get("status", {}).get("selfDeclaredMadeForKids", False):
                raise YouTubeSafetyError("안전 정책: 아동용 영상 설정(true)은 차단됩니다.")

            actual_channel = self.verify_channel_id()
            service = self._get_service()
            media = self._build_media(video_path)
            request = service.videos().insert(part="snippet,status", body=body, media_body=media)
            response = None
            while response is None:
                _, response = request.next_chunk()

            video_id = str(response.get("id", ""))
            privacy = str(body.get("status", {}).get("privacyStatus", "private"))
            title = str(body.get("snippet", {}).get("title", ""))
            entry = self.ledger.record_upload(
                sha256_hash=sha,
                video_id=video_id,
                title=title,
                file_name=video_path.name,
                privacy_status=privacy,
                channel_id=actual_channel,
            )
            return entry

        try:
            return self.approval_queue.execute_approved(
                action_id,
                _do_upload,
                retryable_on_error=True,
            )
        except YouTubeSafetyError:
            raise
        except Exception as exc:
            raise YouTubeSafetyError(format_youtube_error(exc)) from exc

    def fetch_comments(self, video_id: str, max_results: int = 100) -> list[CommentItem]:
        """nextPageToken 페이지네이션을 지원해 최대 max_results개의 댓글을 조회한다."""
        try:
            self.verify_channel_id()
            service = self._get_service()
            items: list[CommentItem] = []
            page_token: str | None = None
            remaining = max(1, int(max_results))

            while remaining > 0:
                batch_size = min(remaining, 100)
                kwargs: dict[str, Any] = {
                    "part": "snippet",
                    "videoId": video_id,
                    "maxResults": batch_size,
                    "textFormat": "plainText",
                }
                if page_token:
                    kwargs["pageToken"] = page_token
                resp = service.commentThreads().list(**kwargs).execute()
                for thread in resp.get("items") or []:
                    top = thread.get("snippet", {}).get("topLevelComment", {})
                    snip = top.get("snippet", {})
                    items.append(
                        CommentItem(
                            comment_id=str(top.get("id", "")),
                            video_id=video_id,
                            author=str(snip.get("authorDisplayName", "")),
                            text=str(snip.get("textDisplay", "")),
                            published_at=str(snip.get("publishedAt", "")),
                        )
                    )
                    remaining -= 1
                    if remaining <= 0:
                        break
                page_token = resp.get("nextPageToken")
                if not page_token:
                    break
            return items
        except YouTubeSafetyError:
            raise
        except Exception as exc:
            raise YouTubeSafetyError(format_youtube_error(exc)) from exc

    def queue_comment_reply(self, comment_id: str, reply_text: str, author_hint: str = "") -> PendingAction:
        clean = reply_text.strip()
        if not clean:
            raise ValueError("답글 내용이 비어 있습니다.")
        target = f"{author_hint} " if author_hint else ""
        return self.approval_queue.enqueue(
            action_type="youtube_reply_comment",
            summary=f"YouTube 댓글 답글 {target}({comment_id}): {clean[:40]}",
            payload={
                "parent_id": comment_id,
                "text": clean,
                "expected_channel_id": self.expected_channel_id,
            },
        )

    def execute_approved_reply(self, action_id: str) -> PendingAction:
        def _do_reply(action: PendingAction) -> dict[str, Any]:
            if action.action_type != "youtube_reply_comment":
                raise YouTubeSafetyError(f"댓글 답글 작업이 아닙니다: {action.action_type}")
            actual_channel = self.verify_channel_id()
            service = self._get_service()
            parent_id = str(action.payload["parent_id"])
            text = str(action.payload["text"])
            resp = (
                service.comments()
                .insert(
                    part="snippet",
                    body={"snippet": {"parentId": parent_id, "textOriginal": text}},
                )
                .execute()
            )
            return {
                "reply_id": str(resp.get("id", "")),
                "parent_id": parent_id,
                "channel_id": actual_channel,
            }

        try:
            return self.approval_queue.execute_approved(
                action_id,
                _do_reply,
                retryable_on_error=False,
            )
        except YouTubeSafetyError:
            raise
        except Exception as exc:
            raise YouTubeSafetyError(format_youtube_error(exc)) from exc
