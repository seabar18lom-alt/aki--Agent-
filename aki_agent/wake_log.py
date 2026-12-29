"""aki-agent v1.4.0 — '아키야' 호출어 이벤트 회전 파일 로그 (`logs/wake_word.log`).

기록하는 것: 시작/중지/에러/재시작(백오프·횟수)/마이크 장치/입력 레벨 요약/인식 결과 요약.
절대 기록하지 않는 것: **원본 오디오(샘플·PCM·WAV)**. 이 모듈에는 오디오 바이트를 넘기는 인자가
아예 없다.

개인정보 보호:
- 인식 결과(전사문)는 그대로 길게 남기지 않고, 공백 정리 + 숫자 마스킹(`#`) + 최대 24자만
  남긴 요약만 기록한다. 전체 문장이 로그에 쌓이지 않게 하기 위함이다.
- 입력 레벨은 청크마다 쓰지 않고 일정 간격(기본 15초)마다 평균/최대/표본 수 요약만 남긴다.
- 표준 라이브러리 `logging.handlers.RotatingFileHandler`로 회전한다(기본 512KB × 3개).
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Sequence

DEFAULT_MAX_BYTES = 512 * 1024
DEFAULT_BACKUP_COUNT = 3
DEFAULT_LEVEL_SUMMARY_INTERVAL_SEC = 15.0
TRANSCRIPT_PREVIEW_CHARS = 24

_WS_RE = re.compile(r"\s+")
_DIGITS_RE = re.compile(r"\d")


def mask_digits(text: Any) -> str:
    """전사문 요약에서 숫자(전화번호·금액 등)는 `#`로 가린다."""
    return _DIGITS_RE.sub("#", str(text or ""))


def summarize_transcript(text: Any, *, max_chars: int = TRANSCRIPT_PREVIEW_CHARS, wake_hit: bool | None = None) -> str:
    """전사문을 짧은 안전 요약으로 바꾼다: `len=12 wake=yes preview="아키야 오늘 뭐#"`."""
    raw = str(text or "")
    collapsed = _WS_RE.sub(" ", raw).strip()
    masked = mask_digits(collapsed)
    preview = masked[:max_chars]
    if len(masked) > max_chars:
        preview += "…"
    parts = [f"len={len(collapsed)}"]
    if wake_hit is not None:
        parts.append(f"wake={'yes' if wake_hit else 'no'}")
    parts.append(f'preview="{preview}"')
    return " ".join(parts)


def summarize_error(message: Any, *, max_chars: int = 200) -> str:
    """에러 문장을 한 줄·최대 길이로 줄여 남긴다."""
    text = _WS_RE.sub(" ", str(message or "")).strip()
    if len(text) > max_chars:
        text = text[:max_chars] + "…"
    return text


def default_wake_log_path(base_dir: str | Path | None = None) -> Path:
    root = Path(base_dir).resolve() if base_dir else Path(__file__).resolve().parent.parent
    return root / "logs" / "wake_word.log"


class WakeEventLogger:
    """회전 파일 로거. 모든 메서드는 예외를 밖으로 던지지 않는다(호출어 흐름 보호)."""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        base_dir: str | Path | None = None,
        max_bytes: int = DEFAULT_MAX_BYTES,
        backup_count: int = DEFAULT_BACKUP_COUNT,
        clock: Any = None,
        level_interval_sec: float = DEFAULT_LEVEL_SUMMARY_INTERVAL_SEC,
        logger_name: str | None = None,
    ) -> None:
        self.path = Path(path) if path is not None else default_wake_log_path(base_dir)
        self.max_bytes = max(256, int(max_bytes))
        self.backup_count = max(0, int(backup_count))
        self._clock = clock or time.monotonic
        self._level_interval_sec = max(0.0, float(level_interval_sec))
        self._lock = threading.Lock()
        self._level_samples = 0
        self._level_sum = 0.0
        self._level_max = 0
        self._last_level_flush = self._clock()
        self._logger: logging.Logger | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            name = logger_name or f"aki_agent.wake_events.{id(self)}"
            lg = logging.getLogger(name)
            lg.setLevel(logging.INFO)
            lg.propagate = False
            handler = RotatingFileHandler(
                str(self.path),
                maxBytes=self.max_bytes,
                backupCount=self.backup_count,
                encoding="utf-8",
                delay=False,
            )
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            lg.handlers = [handler]
            self._logger = lg
            self._handler = handler
        except OSError:
            self._logger = None
            self._handler = None

    def _emit(self, event: str, **fields: Any) -> None:
        lg = self._logger
        if lg is None:
            return
        try:
            payload = json.dumps(fields, ensure_ascii=False, default=str)
            with self._lock:
                lg.info("%s %s", event, payload)
        except Exception:  # noqa: BLE001 - 로그 실패가 호출어를 막지 않는다
            pass

    # -- 이벤트 ---------------------------------------------------------------

    def start(self, *, device: str = "", stt: str = "", phrases: Sequence[str] | None = None) -> None:
        self._emit(
            "start",
            device=str(device or ""),
            stt=str(stt or ""),
            phrases=[str(p) for p in (phrases or [])][:10],
        )

    def stop(self, *, reason: str = "stop") -> None:
        self.flush_level()
        self._emit("stop", reason=str(reason or "stop"))

    def error(self, message: Any, *, context: str = "") -> None:
        self._emit("error", context=str(context or ""), message=summarize_error(message))

    def restart(self, *, attempt: int, delay_sec: float, reason: Any = "", max_delay_sec: float | None = None) -> None:
        fields: dict[str, Any] = {
            "attempt": int(attempt),
            "delay_sec": round(float(delay_sec), 3),
            "reason": summarize_error(reason, max_chars=120),
        }
        if max_delay_sec is not None:
            fields["max_delay_sec"] = round(float(max_delay_sec), 3)
        self._emit("restart", **fields)

    def device(self, *, active: str = "", requested: str = "", warnings: Sequence[str] | None = None) -> None:
        self._emit(
            "device",
            active=str(active or ""),
            requested=str(requested or ""),
            warnings=[summarize_error(w, max_chars=120) for w in (warnings or [])][:5],
        )

    def transcript(self, text: Any, *, wake_phrase: str | None = None, voice_id: str = "") -> None:
        fields: dict[str, Any] = {"summary": summarize_transcript(text, wake_hit=bool(wake_phrase))}
        if wake_phrase:
            fields["phrase"] = str(wake_phrase)
        if voice_id:
            fields["voice_id"] = str(voice_id)
        self._emit("transcript", **fields)

    def voice_id(self, accepted: bool, *, reason: str = "", score: float | None = None, threshold: float | None = None) -> None:
        fields: dict[str, Any] = {"accepted": bool(accepted), "reason": str(reason or "")}
        if score is not None:
            fields["score"] = round(float(score), 4)
        if threshold is not None:
            fields["threshold"] = round(float(threshold), 3)
        self._emit("voice_id", **fields)

    # -- 입력 레벨 요약 -------------------------------------------------------

    def level(self, percent: int | float) -> None:
        """청크마다 호출해도 되도록 샘플만 모으고, 간격이 지나야 요약 한 줄을 기록한다."""
        try:
            val = max(0, min(100, int(percent)))
        except (TypeError, ValueError):
            return
        with self._lock:
            self._level_samples += 1
            self._level_sum += val
            if val > self._level_max:
                self._level_max = val
            now = self._clock()
            due = (now - self._last_level_flush) >= self._level_interval_sec
        if due:
            self.flush_level()

    def flush_level(self) -> None:
        with self._lock:
            n = self._level_samples
            if n <= 0:
                self._last_level_flush = self._clock()
                return
            avg = round(self._level_sum / n, 1)
            peak = int(self._level_max)
            self._level_samples = 0
            self._level_sum = 0.0
            self._level_max = 0
            self._last_level_flush = self._clock()
        self._emit("level_summary", samples=n, avg=avg, max=peak)

    def close(self) -> None:
        with self._lock:
            handler = getattr(self, "_handler", None)
            self._handler = None
            self._logger = None
        if handler is not None:
            try:
                handler.flush()
                handler.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                lg = logging.getLogger(handler.name or "")
                if handler in lg.handlers:
                    lg.removeHandler(handler)
            except Exception:  # noqa: BLE001
                pass

    def read_text(self, max_chars: int = 4000) -> str:
        """최근 로그 꼬리를 읽는다(진단 표시용). 없으면 빈 문자열."""
        try:
            text = self.path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return text[-max_chars:] if len(text) > max_chars else text
