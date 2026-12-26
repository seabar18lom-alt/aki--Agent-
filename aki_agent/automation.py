"""v0.3.0 자동화 루프 모듈: 곡 폴더 감시 -> 렌더 -> 승인 대기 적재 -> 댓글 점검/초안 -> 알림."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from aki_agent.brain import Brain
from aki_agent.video_worker import RenderRequest, VideoWorker
from aki_agent.voice import VoiceEngine
from aki_agent.youtube_worker import YouTubeWorker, compute_sha256

AUDIO_EXTENSIONS = frozenset({".wav", ".mp3", ".flac", ".m4a"})
LYRICS_EXTENSIONS = (".lrc", ".txt")
BG_EXTENSIONS = (".png", ".jpg", ".jpeg")


def send_windows_notification(title: str, message: str, enabled: bool = True) -> bool:
    """Windows 알림(가능하면 Toast, 아니면 콘솔 출력) 전송."""
    print(f"[알림] {title}: {message}")
    if not enabled or sys.platform != "win32":
        return False
    safe_title = title.replace("'", "''")
    safe_msg = message.replace("'", "''")
    ps_script = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
        "$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
        "[Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
        "$texts = $template.GetElementsByTagName('text');"
        f"$texts.Item(0).AppendChild($template.CreateTextNode('{safe_title}')) > $null;"
        f"$texts.Item(1).AppendChild($template.CreateTextNode('{safe_msg}')) > $null;"
        "$toast = [Windows.UI.Notifications.ToastNotification]::new($template);"
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('aki-agent').Show($toast);"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps_script],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0


class ProcessedSourceStore:
    """이미 자동 처리한 곡 소스(SHA-256) 및 초안 생성 완료 댓글 ID 추적."""

    def __init__(self, store_path: Path) -> None:
        self.store_path = Path(store_path)

    def _load(self) -> dict[str, Any]:
        if not self.store_path.exists():
            return {"sources": {}, "drafted_comments": []}
        try:
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("sources", {})
                data.setdefault("drafted_comments", [])
                return data
        except Exception:
            pass
        return {"sources": {}, "drafted_comments": []}

    def _save(self, data: dict[str, Any]) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.store_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.store_path)

    def is_source_processed(self, sha256_hash: str) -> bool:
        return sha256_hash in self._load()["sources"]

    def mark_source_processed(self, sha256_hash: str, output_mp4: str, approval_id: str) -> None:
        data = self._load()
        data["sources"][sha256_hash] = {
            "output_mp4": output_mp4,
            "approval_id": approval_id,
            "processed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        self._save(data)

    def is_comment_drafted(self, comment_id: str) -> bool:
        return comment_id in self._load()["drafted_comments"]

    def mark_comment_drafted(self, comment_id: str) -> None:
        data = self._load()
        if comment_id not in data["drafted_comments"]:
            data["drafted_comments"].append(comment_id)
            self._save(data)


@dataclass(slots=True)
class AutomationReport:
    rendered_and_queued: list[dict[str, str]] = field(default_factory=list)
    comment_replies_queued: list[dict[str, str]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _find_sidecar(audio_path: Path, extensions: tuple[str, ...]) -> Path | None:
    stem = audio_path.with_suffix("")
    for ext in extensions:
        cand = Path(f"{stem}{ext}")
        if cand.exists():
            return cand.resolve()
    return None


def _load_sidecar_meta(audio_path: Path) -> dict[str, Any]:
    meta_path = audio_path.with_suffix(".json")
    if not meta_path.exists():
        return {}
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


class AutomationLoop:
    """소스 폴더 감시 -> 렌더 -> 승인 대기 큐 등록 -> 댓글 초안 생성/승인 대기 -> 알림."""

    def __init__(
        self,
        watch_dir: Path,
        video_output_dir: Path,
        video_worker: VideoWorker,
        youtube_worker: YouTubeWorker,
        brain: Brain,
        voice: VoiceEngine,
        store: ProcessedSourceStore,
        auto_cfg: dict[str, Any] | None = None,
        notifier: Callable[[str, str], Any] | None = None,
    ) -> None:
        self.watch_dir = Path(watch_dir).resolve()
        self.video_output_dir = Path(video_output_dir).resolve()
        self.video_worker = video_worker
        self.youtube_worker = youtube_worker
        self.brain = brain
        self.voice = voice
        self.store = store
        self.cfg = auto_cfg or {}
        self._notifier = notifier or (
            lambda t, m: send_windows_notification(t, m, enabled=bool(self.cfg.get("windows_toast", True)))
        )

    def _announce(self, title: str, message: str) -> None:
        self._notifier(title, message)
        if bool(self.cfg.get("speak_notifications", False)):
            try:
                self.voice.speak(message, play=True)
            except Exception:
                pass

    def _scan_sources(self) -> list[Path]:
        if not self.watch_dir.exists():
            return []
        return sorted(
            p.resolve()
            for p in self.watch_dir.iterdir()
            if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS
        )

    def run_once(self, check_comments: bool = True, video_ids: list[str] | None = None) -> AutomationReport:
        report = AutomationReport()
        self.video_output_dir.mkdir(parents=True, exist_ok=True)

        # 1) 신규 곡 소스 렌더 -> 승인 큐 적재 (절대 자동 업로드하지 않음)
        for audio in self._scan_sources():
            sha = compute_sha256(audio)
            if self.store.is_source_processed(sha):
                continue
            meta = _load_sidecar_meta(audio)
            title = str(meta.get("title") or audio.stem)
            artist = str(meta.get("artist") or "")
            description = str(meta.get("description") or "")
            tags = list(meta.get("tags") or [])
            out_mp4 = (self.video_output_dir / f"{audio.stem}.mp4").resolve()

            req = RenderRequest(
                audio_path=audio,
                output_path=out_mp4,
                lyrics_path=_find_sidecar(audio, LYRICS_EXTENSIONS),
                background_path=_find_sidecar(audio, BG_EXTENSIONS),
                title=title,
                artist=artist or None,
                template=meta.get("template"),
                color_theme=meta.get("color_theme"),
                dim=meta.get("dim"),
                accent=meta.get("accent"),
                lyrics_offset=meta.get("lyrics_offset"),
            )
            try:
                self.video_worker.render(req, verify_probe=True)
                action = self.youtube_worker.queue_upload(
                    video_path=out_mp4,
                    title=title,
                    description=description,
                    tags=tags,
                )
                self.store.mark_source_processed(sha, str(out_mp4), action.action_id)
                report.rendered_and_queued.append(
                    {"audio": str(audio), "output": str(out_mp4), "approval_id": action.action_id}
                )
                self._announce(
                    "aki-agent 렌더 완료 · 승인 대기",
                    f"'{title}' 렌더가 끝나 업로드 승인 큐({action.action_id})에 올렸습니다.",
                )
            except Exception as exc:
                msg = f"소스 처리 실패 ({audio.name}): {exc}"
                report.errors.append(msg)
                self._announce("aki-agent 자동화 오류", msg)

        # 2) 댓글 점검 -> brain 답글 초안 생성 -> 승인 큐 적재 (절대 자동 게시하지 않음)
        if check_comments:
            target_ids = video_ids if video_ids is not None else list(self.cfg.get("comment_check_video_ids", []))
            for vid in target_ids:
                try:
                    comments = self.youtube_worker.fetch_comments(vid, max_results=50)
                except Exception as exc:
                    report.errors.append(f"댓글 조회 실패 ({vid}): {exc}")
                    continue
                for c in comments:
                    if self.store.is_comment_drafted(c.comment_id):
                        continue
                    try:
                        prompt = (
                            f"다음 유튜브 댓글에 대한 짧고 정중한 한국어 답글 초안을 1~2문장으로 작성하세요.\n"
                            f"작성자: {c.author}\n댓글: {c.text}"
                        )
                        reply = self.brain.chat(prompt)
                        action = self.youtube_worker.queue_comment_reply(
                            comment_id=c.comment_id,
                            reply_text=reply.text,
                            author_hint=c.author,
                        )
                        self.store.mark_comment_drafted(c.comment_id)
                        report.comment_replies_queued.append(
                            {"comment_id": c.comment_id, "approval_id": action.action_id}
                        )
                        self._announce(
                            "aki-agent 댓글 답글 승인 대기",
                            f"{c.author} 댓글의 답글 초안이 승인 큐({action.action_id})에 등록되었습니다.",
                        )
                    except Exception as exc:
                        report.errors.append(f"댓글 초안 실패 ({c.comment_id}): {exc}")

        return report

    def watch(
        self,
        poll_interval_sec: float | None = None,
        comment_poll_interval_sec: float | None = None,
        max_cycles: int | None = None,
    ) -> None:
        """폴더와 댓글을 주기적으로 감시한다. Ctrl+C로 종료."""
        poll_sec = float(poll_interval_sec or self.cfg.get("poll_interval_sec", 60))
        comment_sec = float(comment_poll_interval_sec or self.cfg.get("comment_poll_interval_sec", 900))
        last_comment_ts = 0.0
        cycles = 0

        print(f"[감시 시작] 소스 폴더: {self.watch_dir} (주기 {poll_sec:.0f}초, Ctrl+C 종료)")
        while True:
            now = time.monotonic()
            should_check_comments = (now - last_comment_ts) >= comment_sec
            report = self.run_once(check_comments=should_check_comments)
            if should_check_comments:
                last_comment_ts = now
            if report.rendered_and_queued or report.comment_replies_queued:
                print(
                    f"[사이클 결과] 렌더+승인대기 {len(report.rendered_and_queued)}건 / "
                    f"댓글답글대기 {len(report.comment_replies_queued)}건"
                )
            for err in report.errors:
                print(f"[경고] {err}")

            cycles += 1
            if max_cycles is not None and cycles >= max_cycles:
                break
            try:
                time.sleep(poll_sec)
            except KeyboardInterrupt:
                print("\n[감시 종료] 사용자 요청으로 종료했습니다.")
                break
