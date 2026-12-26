"""audio-video-program- CLI 래퍼 및 ffprobe 결과 검증 모듈.

v0.2.1 수정:
- `--dim` 을 lyricsync.cli 계약에 맞춰 0~90 정수 퍼센트로 처리 (config `default_dim` 등 실수 값이 와도 정수 문자열로 전달)

v0.2 주요 수정:
- `--preview <png 경로>` + `--preview-time <초>` 실제 lyricsync.cli 계약 반영 (대표 프레임 1장 미리보기)
- `repo_path/.venv` Python 인터프리터 자동 탐지 (PySide6 확보)
- `cwd=repo_path` 실행 전 모든 파일 경로를 절대경로로 resolve()
- `--title`, `--artist`, `--template`, `--color-theme`, `--dim`, `--accent`, `--lyrics-offset` 옵션 노출
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

DEFAULT_SIZE = "가로 FHD · 1920×1080"


class VideoWorkerError(RuntimeError):
    """영상 렌더 또는 ffprobe 검증 실패."""


def _format_dim(value: Any) -> str:
    """`--dim` 은 lyricsync.cli 계약상 0~90 정수 퍼센트만 허용한다.

    CLI 인자(int) 외에 config `default_dim` 이나 곡 메타데이터 JSON 에 `30.0` 같은
    실수가 들어와도 `"30"` 처럼 정수 문자열로 전달해 argparse 오류를 막는다.
    """
    if isinstance(value, bool):
        raise VideoWorkerError(f"--dim 값이 올바르지 않습니다: {value!r}")
    try:
        return str(int(round(float(value))))
    except (TypeError, ValueError, OverflowError) as exc:
        raise VideoWorkerError(f"--dim 값이 올바르지 않습니다: {value!r}") from exc


def resolve_video_python(repo_path: Path, configured: str = "") -> str:
    """video.python_executable 미지정 시 repo_path/.venv 파이썬을 우선 자동 탐지한다."""
    if configured and configured.strip():
        return configured.strip()
    candidates = (
        repo_path / ".venv" / "Scripts" / "python.exe",
        repo_path / ".venv" / "bin" / "python",
    )
    for cand in candidates:
        if cand.exists():
            return str(cand.resolve())
    return sys.executable


@dataclass(slots=True)
class RenderRequest:
    audio_path: Path
    output_path: Path
    lyrics_path: Path | None = None
    background_path: Path | None = None
    size: str = DEFAULT_SIZE
    encoder: str = "auto"
    title: str | None = None
    artist: str | None = None
    template: str | None = None
    color_theme: str | None = None
    dim: int | None = None
    accent: str | None = None
    lyrics_offset: float | None = None
    preview_path: Path | None = None  # 대표 프레임 1장 PNG 저장 경로
    preview_time: float | None = None  # 대표 프레임 추출 시각(초)
    dry_run: bool = False
    json_output: bool = False
    extra_args: list[str] = field(default_factory=list)


@dataclass(slots=True)
class MediaProbe:
    path: Path
    duration_sec: float
    size_bytes: int
    width: int = 0
    height: int = 0
    video_codec: str = ""
    audio_codec: str = ""


class VideoWorker:
    """`python -m lyricsync.cli` 호출을 안전하게 감싸는 래퍼."""

    def __init__(
        self,
        video_cfg: dict[str, Any],
        repo_path: Path,
        runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    ) -> None:
        self.cfg = video_cfg
        self.repo_path = Path(repo_path).resolve()
        self._runner = runner or subprocess.run

    @property
    def python_executable(self) -> str:
        configured = str(self.cfg.get("python_executable", "")).strip()
        return resolve_video_python(self.repo_path, configured)

    @property
    def cli_module(self) -> str:
        return str(self.cfg.get("cli_module", "lyricsync.cli")).strip() or "lyricsync.cli"

    @staticmethod
    def _abs(path: Path) -> str:
        return str(Path(path).expanduser().resolve())

    def build_command(self, req: RenderRequest) -> list[str]:
        cmd = [
            self.python_executable,
            "-m",
            self.cli_module,
            "--audio",
            self._abs(req.audio_path),
            "--output",
            self._abs(req.output_path),
            "--encoder",
            req.encoder or str(self.cfg.get("default_encoder", "auto")),
            "--size",
            req.size or str(self.cfg.get("default_size", DEFAULT_SIZE)),
        ]
        if req.lyrics_path is not None:
            cmd.extend(["--lyrics", self._abs(req.lyrics_path)])
        if req.background_path is not None:
            cmd.extend(["--background", self._abs(req.background_path)])

        # 메타데이터 및 스타일 옵션
        if req.title:
            cmd.extend(["--title", str(req.title)])
        if req.artist:
            cmd.extend(["--artist", str(req.artist)])
        template = req.template or self.cfg.get("default_template")
        if template:
            cmd.extend(["--template", str(template)])
        color_theme = req.color_theme or self.cfg.get("default_color_theme")
        if color_theme:
            cmd.extend(["--color-theme", str(color_theme)])
        dim_val = req.dim if req.dim is not None else self.cfg.get("default_dim")
        if dim_val is not None:
            cmd.extend(["--dim", _format_dim(dim_val)])
        accent = req.accent or self.cfg.get("default_accent")
        if accent:
            cmd.extend(["--accent", str(accent)])
        offset_val = (
            req.lyrics_offset if req.lyrics_offset is not None else self.cfg.get("default_lyrics_offset")
        )
        if offset_val is not None and float(offset_val) != 0.0:
            cmd.extend(["--lyrics-offset", str(offset_val)])

        # 대표 프레임 1장 미리보기 계약 (--preview <png> [--preview-time <sec>])
        if req.preview_path is not None:
            cmd.extend(["--preview", self._abs(req.preview_path)])
            if req.preview_time is not None:
                cmd.extend(["--preview-time", str(req.preview_time)])
        elif req.preview_time is not None:
            raise VideoWorkerError("--preview-time 옵션은 --preview <png 경로>와 함께 지정해야 합니다.")

        if req.dry_run:
            cmd.append("--dry-run")
        if req.json_output or req.dry_run:
            cmd.append("--json")
        if req.extra_args:
            cmd.extend(req.extra_args)
        return cmd

    def dry_run_validate(self, req: RenderRequest) -> dict[str, Any]:
        dry_req = RenderRequest(
            audio_path=req.audio_path,
            output_path=req.output_path,
            lyrics_path=req.lyrics_path,
            background_path=req.background_path,
            size=req.size,
            encoder=req.encoder,
            title=req.title,
            artist=req.artist,
            template=req.template,
            color_theme=req.color_theme,
            dim=req.dim,
            accent=req.accent,
            lyrics_offset=req.lyrics_offset,
            preview_path=req.preview_path,
            preview_time=req.preview_time,
            dry_run=True,
            json_output=True,
            extra_args=list(req.extra_args),
        )
        cmd = self.build_command(dry_req)
        proc = self._runner(
            cmd,
            cwd=str(self.repo_path) if self.repo_path.exists() else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=int(self.cfg.get("timeout_sec", 1800)),
            check=False,
        )
        if proc.returncode != 0:
            raise VideoWorkerError(
                f"dry-run 검증 실패 (code={proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}"
            )
        raw = proc.stdout.strip()
        try:
            parsed = json.loads(raw) if raw else {}
        except json.JSONDecodeError as exc:
            raise VideoWorkerError(f"dry-run JSON 파싱 실패: {exc}\n출력: {raw[:400]}") from exc
        if not isinstance(parsed, dict):
            raise VideoWorkerError("dry-run JSON 응답이 객체(dict) 형식이 아닙니다.")
        return parsed

    def render(self, req: RenderRequest, verify_probe: bool = True) -> MediaProbe | None:
        output_abs = Path(self._abs(req.output_path))
        output_abs.parent.mkdir(parents=True, exist_ok=True)
        if req.preview_path is not None:
            Path(self._abs(req.preview_path)).parent.mkdir(parents=True, exist_ok=True)

        cmd = self.build_command(req)
        proc = self._runner(
            cmd,
            cwd=str(self.repo_path) if self.repo_path.exists() else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=int(self.cfg.get("timeout_sec", 1800)),
            check=False,
        )
        if proc.returncode != 0:
            raise VideoWorkerError(
                f"렌더 실패 (code={proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}"
            )
        if req.dry_run or req.preview_path is not None or not verify_probe:
            return None
        return self.probe_media(output_abs)

    def probe_media(self, video_path: Path) -> MediaProbe:
        video_path = Path(self._abs(video_path))
        ffprobe = shutil.which("ffprobe")
        if not ffprobe:
            raise VideoWorkerError("ffprobe를 PATH에서 찾을 수 없습니다.")
        if not video_path.exists():
            raise VideoWorkerError(f"렌더 결과 파일이 없습니다: {video_path}")

        cmd = [
            ffprobe,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(video_path),
        ]
        proc = self._runner(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
        if proc.returncode != 0:
            raise VideoWorkerError(f"ffprobe 실패: {proc.stderr.strip()}")
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise VideoWorkerError(f"ffprobe JSON 파싱 실패: {exc}") from exc

        fmt = data.get("format", {})
        streams = data.get("streams", [])
        duration = float(fmt.get("duration", 0.0) or 0.0)
        size_bytes = int(fmt.get("size", 0) or video_path.stat().st_size)

        width = 0
        height = 0
        v_codec = ""
        a_codec = ""
        for st in streams:
            stype = st.get("codec_type")
            if stype == "video" and not v_codec:
                v_codec = str(st.get("codec_name", ""))
                width = int(st.get("width", 0) or 0)
                height = int(st.get("height", 0) or 0)
            elif stype == "audio" and not a_codec:
                a_codec = str(st.get("codec_name", ""))

        return MediaProbe(
            path=video_path,
            duration_sec=duration,
            size_bytes=size_bytes,
            width=width,
            height=height,
            video_codec=v_codec,
            audio_codec=a_codec,
        )
