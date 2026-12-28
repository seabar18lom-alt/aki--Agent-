"""aki-agent v0.7.1 시스템 트레이 앱 + 대화 창 + 설정 UI + 자동 업데이트 + '아키야' 호출 팝업 연동.

v0.7.1: 설정 창 '음성 호출' 탭에 입력 장치 드롭다운·되돌림 장치 경고·실시간 입력 레벨/최근 들린 문장 진단,
트레이 호출 테스트 알림을 추가했습니다.

설계 원칙:
- PySide6는 `run_tray_app()` 내부에서만 지연(lazy) import 한다.
- 설정 저장(`save_tray_settings`)은 `config/agent.json`의 UI 노출 필드만 병합 갱신하고
  기존 사용자의 나머지 설정(youtube, paths, memory 등)은 절대 덮어쓰지 않는다.
- `edge_tts` 폴백 발생 시 원인을 한국어로 요약해 트레이 상태/툴팁/배지/알림에 명확히 표시한다.
- 대화 창은 멀티라인 입력(Enter 전송 / Shift+Enter 줄바꿈), 응답 중 상태 표시, 말풍선 자동 스크롤,
  음성 재생 중지/다시듣기, 현재 `.pth`/`.ckpt`/`.wav` 상태 배지를 제공한다.
- 트레이 메뉴 `업데이트 확인` 및 시작 시 자동 확인을 `perform_update()`에 실제 연결한다.
"""

from __future__ import annotations

import html
import json
import math
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from aki_agent import __version__ as PACKAGE_VERSION
from aki_agent.approval import ApprovalQueue
from aki_agent.brain import Brain, BrainError, DailyCostTracker, LocalMemory
from aki_agent.config import AgentConfig, load_config
from aki_agent.gpt_sovits_server import GPTSoVITSServerManager, ServerStatus, apply_weights, discover_gpt_sovits_dirs
from aki_agent.job_watcher import JobWatcher
from aki_agent.progress import (
    STATE_BUSY,
    ProgressSnapshot,
    ProgressTracker,
    create_progress_card,
    get_progress_tracker,
    resolve_progress_enabled,
)
from aki_agent.remote_api import RemoteAPIServer
from aki_agent.skydive import build_skydive_handler
from aki_agent.updater import (
    UpdateError,
    UpdateInfo,
    check_for_update,
    launched_by_launcher,
    parse_version,
    perform_update,
)
from aki_agent.voice import (
    AudioPlaybackController,
    VoiceEngine,
    format_voice_fallback_notice_ko,
    summarize_fallback_reason_ko,
)
from aki_agent.wake_popup import create_wake_popup
from aki_agent.wake_word import (
    DEFAULT_ACK_PHRASES,
    DEFAULT_INPUT_DEVICE_LABEL,
    DEFAULT_WAKE_PHRASES,
    STT_BACKEND_CHOICES,
    AudioInputDevice,
    WakeConversation,
    WakeWordConfig,
    WakeWordListener,
    build_stt_backend,
    format_device_display_label,
    format_input_diagnostics,
    format_missing_device_label,
    format_wake_test_notice,
    list_audio_input_devices,
    loopback_device_warning,
    resolve_input_device_name,
    wake_config_from_agent,
)


def effective_app_version(cfg_version: str | None = None, package_version: str = PACKAGE_VERSION) -> str:
    """패키지 코드 버전과 설정 파일 버전 중 더 높은 값을 반환한다(업데이트 후 루프 방지)."""
    pkg = str(package_version or "0.0.0").strip().lstrip("vV")
    cfg_v = str(cfg_version or "").strip().lstrip("vV")
    if not cfg_v:
        return pkg
    if parse_version(cfg_v) > parse_version(pkg):
        return cfg_v
    return pkg


@dataclass(slots=True)
class TraySettings:
    voice_enabled: bool = True
    gpt_sovits_enabled: bool = True
    server_auto_start: bool = True
    server_install_dir: str = ""
    server_python_exe: str = "runtime/python.exe"
    server_yaml: str = "GPT_SoVITS/configs/tts_infer.yaml"
    # v0.7.3: None = '이 설정에서 가중치 경로를 건드리지 않음(기존 config 값 사용)'
    #        "" = '명시적으로 비어 있음' → server_diagnostics가 빈 경로 경고를 낸다.
    sovits_weights_path: str | None = None
    gpt_weights_path: str | None = None
    ref_audio_path: str = "assets/18_ref_cut.wav"
    text_split_method: str = "cut1"
    temperature: float | int = 1
    auto_play: bool = True
    updater_enabled: bool = False
    updater_manifest_url: str = ""
    updater_auto_apply: bool = False
    # v0.8.0: 작업 진행률 표시(트레이 툴팁·미니 진행 카드). None이면 기존 config 값을 건드리지 않는다.
    progress_enabled: bool | None = None
    # v0.7.0 '아키야' 호출어·팝업 설정: None이면 기존 config/agent.json 값을 건드리지 않는다.
    wake_word_enabled: bool | None = None
    wake_word_phrases: list[str] | None = None
    wake_word_stt_backend: str | None = None
    wake_word_auto_hide_sec: float | None = None
    wake_word_ack_phrases: list[str] | None = None
    # v0.7.1 입력 장치("" = 시스템 기본 사용, 그 외 QAudioDevice.description() 이름)
    wake_word_input_device: str | None = None
    # 하이브리드 LLM 설정: None이면 기존 config/agent.json 값을 그대로 보존한다.
    ollama_host: str | None = None
    ollama_model: str | None = None
    hybrid_enabled: bool | None = None
    fallback_api_enabled: bool | None = None
    fallback_api_base_url: str | None = None
    fallback_api_model: str | None = None
    fallback_api_key_env: str | None = None


def _normalize_temperature(raw: Any) -> float | int:
    """v0.7.3: temperature 설정값을 정리한다. None/빈 문자열/숫자가 아니면 기본값 1."""
    if raw is None or isinstance(raw, bool):
        return 1
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return 1
        try:
            val = float(s)
        except ValueError:
            return 1
    else:
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return 1
    if not math.isfinite(val):
        return 1
    return int(val) if val.is_integer() else val


def _short_name(path_str: str, fallback: str = "(기본값)") -> str:
    s = str(path_str or "").strip()
    return Path(s).name if s else fallback


def format_model_badges(cfg: AgentConfig, last_voice_status: str = "") -> dict[str, str]:
    """대화 창 상단 배지에 표시할 현재 `.pth`/`.ckpt`/`.wav` 및 보이스 상태를 반환한다."""
    gs = (cfg.voice or {}).get("gpt_sovits", {}) or {}
    return {
        "pth": _short_name(gs.get("sovits_weights_path", ""), "(기본값)"),
        "ckpt": _short_name(gs.get("gpt_weights_path", ""), "(기본값)"),
        "wav": _short_name(gs.get("ref_audio_path", ""), "(미지정)"),
        "voice_status": str(last_voice_status or "대기 중"),
    }


def format_status_summary(cfg: AgentConfig, last_voice_status: str = "") -> str:
    """현재 적용된 모델(.pth/.ckpt)·레퍼런스 음성 파일명과 보이스 상태를 요약한다."""
    badges = format_model_badges(cfg, last_voice_status)
    lines = [
        f"SoVITS(.pth): {badges['pth']}",
        f"GPT(.ckpt): {badges['ckpt']}",
        f"레퍼런스: {badges['wav']}",
    ]
    if last_voice_status:
        lines.append(f"보이스 상태: {last_voice_status}")
    return " | ".join(lines)


def format_chat_bubble_html(role: str, text: str, meta: str = "") -> str:
    """대화 로그용 HTML 이스케이프 말풍선 마크업을 생성한다."""
    safe_text = html.escape(str(text or "")).replace("\n", "<br>")
    safe_meta = html.escape(str(meta or "").strip())
    if role == "user":
        return (
            "<div style='margin:6px 0 6px 40px; padding:8px 11px; "
            "background-color:#E7F0FD; border-radius:10px; color:#1B2A4A;'>"
            "<b>나</b><br>"
            f"{safe_text}"
            "</div>"
        )
    if role == "system":
        return (
            "<div style='margin:4px 0; padding:6px 10px; "
            "background-color:#FFF7E6; border-radius:8px; color:#7A4F01; font-size:12px;'>"
            f"{safe_text}"
            "</div>"
        )
    meta_html = (
        f"<div style='margin-top:4px; color:#667085; font-size:11px;'>[{safe_meta}]</div>"
        if safe_meta
        else ""
    )
    return (
        "<div style='margin:6px 40px 6px 0; padding:8px 11px; "
        "background-color:#F3F4F6; border-radius:10px; color:#1F2937;'>"
        "<b>아키</b><br>"
        f"{safe_text}"
        f"{meta_html}"
        "</div>"
    )


def load_tray_settings(cfg: AgentConfig) -> TraySettings:
    voice = cfg.voice or {}
    gs = voice.get("gpt_sovits", {}) or {}
    srv = gs.get("server", {}) or {}
    extra = gs.get("extra_params", {}) or {}
    upd = cfg.updater or {}
    brain = cfg.brain or {}
    hybrid = brain.get("hybrid", {}) if isinstance(brain.get("hybrid"), dict) else {}
    fb = brain.get("fallback_api", {}) if isinstance(brain.get("fallback_api"), dict) else {}

    temp = _normalize_temperature(extra.get("temperature", 1))
    wake_raw = cfg.raw.get("wake_word") if isinstance(getattr(cfg, "raw", None), dict) else None
    wake = WakeWordConfig.from_dict(wake_raw)
    return TraySettings(
        voice_enabled=bool(voice.get("enabled", True)),
        gpt_sovits_enabled=bool(gs.get("enabled", True)),
        server_auto_start=bool(srv.get("auto_start", True)),
        server_install_dir=str(srv.get("install_dir", "") or ""),
        server_python_exe=str(srv.get("python_exe", "runtime/python.exe") or "runtime/python.exe"),
        server_yaml=str(srv.get("yaml", "GPT_SoVITS/configs/tts_infer.yaml") or "GPT_SoVITS/configs/tts_infer.yaml"),
        sovits_weights_path=str(gs.get("sovits_weights_path", "") or ""),
        gpt_weights_path=str(gs.get("gpt_weights_path", "") or ""),
        ref_audio_path=str(gs.get("ref_audio_path", "assets/18_ref_cut.wav") or "assets/18_ref_cut.wav"),
        text_split_method=str(gs.get("text_split_method", "cut1") or "cut1"),
        temperature=temp,
        auto_play=bool(voice.get("auto_play", True)),
        updater_enabled=bool(upd.get("enabled", False)),
        updater_manifest_url=str(upd.get("manifest_url", "") or ""),
        updater_auto_apply=bool(upd.get("auto_apply", False)),
        progress_enabled=resolve_progress_enabled(cfg.raw),
        wake_word_enabled=bool(wake.enabled),
        wake_word_phrases=list(wake.phrases),
        wake_word_stt_backend=str(wake.stt_backend),
        wake_word_auto_hide_sec=float(wake.auto_hide_sec),
        wake_word_ack_phrases=list(wake.ack_phrases),
        wake_word_input_device=str(wake.input_device or ""),
        ollama_host=str(brain.get("ollama_host", "http://127.0.0.1:11434") or "http://127.0.0.1:11434"),
        ollama_model=str(brain.get("ollama_model", "qwen2.5:7b") or "qwen2.5:7b"),
        hybrid_enabled=bool(hybrid.get("enabled", True)),
        fallback_api_enabled=bool(fb.get("enabled", True)),
        fallback_api_base_url=str(
            fb.get("base_url", "https://generativelanguage.googleapis.com/v1beta/openai")
            or "https://generativelanguage.googleapis.com/v1beta/openai"
        ),
        fallback_api_model=str(fb.get("model", "gemini-2.5-flash") or "gemini-2.5-flash"),
        fallback_api_key_env=str(fb.get("api_key_env", "GEMINI_API_KEY") or "GEMINI_API_KEY"),
    )


def save_tray_settings(base_dir: Path, settings: TraySettings) -> Path:
    """config/agent.json의 보이스/서버/가중치/업데이터/하이브리드 LLM 항목만 안전하게 병합 저장한다(다른 키 보존)."""
    cfg_path = Path(base_dir).resolve() / "config" / "agent.json"
    example_path = Path(base_dir).resolve() / "config" / "agent.example.json"

    if cfg_path.exists():
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    elif example_path.exists():
        data = json.loads(example_path.read_text(encoding="utf-8"))
    else:
        data = {}

    if not isinstance(data, dict):
        raise ValueError("config/agent.json 형식이 올바르지 않습니다.")

    voice = data.setdefault("voice", {})
    voice["enabled"] = bool(settings.voice_enabled)
    voice["auto_play"] = bool(settings.auto_play)

    gs = voice.setdefault("gpt_sovits", {})
    gs["enabled"] = bool(settings.gpt_sovits_enabled)
    if settings.sovits_weights_path is not None:
        gs["sovits_weights_path"] = str(settings.sovits_weights_path).strip()
    if settings.gpt_weights_path is not None:
        gs["gpt_weights_path"] = str(settings.gpt_weights_path).strip()
    gs["ref_audio_path"] = str(settings.ref_audio_path).strip()
    gs["text_split_method"] = str(settings.text_split_method).strip() or "cut1"
    extra = gs.setdefault("extra_params", {})
    if isinstance(extra, dict):
        extra["temperature"] = _normalize_temperature(settings.temperature)

    srv = gs.setdefault("server", {})
    srv["auto_start"] = bool(settings.server_auto_start)
    srv["install_dir"] = str(settings.server_install_dir).strip()
    srv["python_exe"] = str(settings.server_python_exe).strip() or "runtime/python.exe"
    srv["yaml"] = str(settings.server_yaml).strip() or "GPT_SoVITS/configs/tts_infer.yaml"

    upd = data.setdefault("updater", {})
    upd["enabled"] = bool(settings.updater_enabled)
    upd["manifest_url"] = str(settings.updater_manifest_url).strip()
    upd["auto_apply"] = bool(settings.updater_auto_apply)

    if settings.progress_enabled is not None:
        prog = data.setdefault("progress", {})
        if isinstance(prog, dict):
            prog["enabled"] = bool(settings.progress_enabled)

    if any(
        val is not None
        for val in (
            settings.ollama_host,
            settings.ollama_model,
            settings.hybrid_enabled,
            settings.fallback_api_enabled,
            settings.fallback_api_base_url,
            settings.fallback_api_model,
            settings.fallback_api_key_env,
        )
    ):
        brain = data.setdefault("brain", {})
        if settings.ollama_host is not None:
            brain["ollama_host"] = str(settings.ollama_host).strip() or "http://127.0.0.1:11434"
        if settings.ollama_model is not None:
            brain["ollama_model"] = str(settings.ollama_model).strip() or "qwen2.5:7b"
        if settings.hybrid_enabled is not None:
            hybrid = brain.setdefault("hybrid", {})
            if isinstance(hybrid, dict):
                hybrid["enabled"] = bool(settings.hybrid_enabled)
        if any(
            val is not None
            for val in (
                settings.fallback_api_enabled,
                settings.fallback_api_base_url,
                settings.fallback_api_model,
                settings.fallback_api_key_env,
            )
        ):
            fb = brain.setdefault("fallback_api", {})
            if isinstance(fb, dict):
                if settings.fallback_api_enabled is not None:
                    fb["enabled"] = bool(settings.fallback_api_enabled)
                if settings.fallback_api_base_url is not None:
                    fb["base_url"] = (
                        str(settings.fallback_api_base_url).strip()
                        or "https://generativelanguage.googleapis.com/v1beta/openai"
                    )
                if settings.fallback_api_model is not None:
                    fb["model"] = str(settings.fallback_api_model).strip() or "gemini-2.5-flash"
                if settings.fallback_api_key_env is not None:
                    fb["api_key_env"] = str(settings.fallback_api_key_env).strip() or "GEMINI_API_KEY"

    wake_updates = {
        "enabled": settings.wake_word_enabled,
        "phrases": settings.wake_word_phrases,
        "stt_backend": settings.wake_word_stt_backend,
        "auto_hide_sec": settings.wake_word_auto_hide_sec,
        "ack_phrases": settings.wake_word_ack_phrases,
        "input_device": settings.wake_word_input_device,
    }
    if any(val is not None for val in wake_updates.values()):
        wake = data.get("wake_word")
        if not isinstance(wake, dict):
            wake = {}
            data["wake_word"] = wake
        if settings.wake_word_enabled is not None:
            wake["enabled"] = bool(settings.wake_word_enabled)
        if settings.wake_word_phrases is not None:
            phrases = [str(p).strip() for p in settings.wake_word_phrases if str(p).strip()]
            wake["phrases"] = phrases or list(DEFAULT_WAKE_PHRASES)
        if settings.wake_word_stt_backend is not None:
            backend = str(settings.wake_word_stt_backend).strip().lower().replace("-", "_")
            wake["stt_backend"] = backend if backend in STT_BACKEND_CHOICES else "auto"
        if settings.wake_word_auto_hide_sec is not None:
            try:
                wake["auto_hide_sec"] = max(1.0, float(settings.wake_word_auto_hide_sec))
            except (TypeError, ValueError):
                pass
        if settings.wake_word_ack_phrases is not None:
            acks = [str(a).strip() for a in settings.wake_word_ack_phrases if str(a).strip()]
            wake["ack_phrases"] = acks or list(DEFAULT_ACK_PHRASES)
        if settings.wake_word_input_device is not None:
            # ""는 '시스템 기본 사용'을 뜻하며 키를 지우지 않고 빈 문자열로 저장한다.
            wake["input_device"] = str(settings.wake_word_input_device).strip()

    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cfg_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(cfg_path)
    return cfg_path


def save_wake_word_enabled(base_dir: Path, enabled: bool) -> Path:
    """트레이 토글용: config/agent.json의 wake_word.enabled만 최소 변경으로 저장한다(다른 키 보존)."""
    cfg_path = Path(base_dir).resolve() / "config" / "agent.json"
    example_path = Path(base_dir).resolve() / "config" / "agent.example.json"
    if cfg_path.exists():
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    elif example_path.exists():
        data = json.loads(example_path.read_text(encoding="utf-8"))
    else:
        data = {}
    if not isinstance(data, dict):
        raise ValueError("config/agent.json 형식이 올바르지 않습니다.")
    wake = data.get("wake_word")
    if not isinstance(wake, dict):
        wake = {}
        data["wake_word"] = wake
    wake["enabled"] = bool(enabled)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cfg_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(cfg_path)
    return cfg_path


class TrayController:
    """PySide6 UI와 분리된 트레이 백엔드 컨트롤러 (단위 테스트 가능)."""

    def __init__(
        self,
        base_dir: Path | None = None,
        cfg: AgentConfig | None = None,
        server_manager: GPTSoVITSServerManager | None = None,
        brain_factory: Callable[[AgentConfig], Brain] | None = None,
        voice_factory: Callable[[AgentConfig], VoiceEngine] | None = None,
        weights_applier: Callable[..., tuple[bool, str]] | None = None,
        update_checker: Callable[..., UpdateInfo | None] | None = None,
        update_performer: Callable[..., dict[str, Any]] | None = None,
        playback: AudioPlaybackController | None = None,
        app_version: str | None = None,
        job_watcher: JobWatcher | None = None,
        remote_api: RemoteAPIServer | None = None,
        progress: ProgressTracker | None = None,
    ) -> None:
        self.base_dir = Path(base_dir).resolve() if base_dir else Path(__file__).resolve().parent.parent
        self.cfg = cfg or load_config(base_dir=self.base_dir, ensure_dirs=True)
        self.progress = progress if progress is not None else get_progress_tracker()
        self.progress.set_enabled(resolve_progress_enabled(self.cfg.raw))
        gs_srv = (self.cfg.voice.get("gpt_sovits", {}) or {}).get("server", {}) or {}
        self.server = server_manager or GPTSoVITSServerManager(gs_srv, base_dir=self.base_dir, progress=self.progress)
        self.playback = playback or AudioPlaybackController()
        self._brain_factory = brain_factory or self._default_brain
        self._voice_factory = voice_factory or self._default_voice
        self._weights_applier = weights_applier or apply_weights
        self._update_checker = update_checker or check_for_update
        self._update_performer = update_performer or perform_update
        self._explicit_app_version = app_version
        self.last_server_status: ServerStatus | None = None
        self.last_voice_status: str = "대기 중"
        self.last_update_status: str = ""
        self.last_remote_status: str = "원격 비활성"
        self.last_audio_path: Path | None = None
        self.job_watcher: JobWatcher | None = job_watcher
        self.remote_api: RemoteAPIServer | None = remote_api
        # v0.9.1: 원격 agent.update가 업데이트 핸드오버를 띄운 뒤 앱을 종료시키는 훅(트레이 메인에서 연결)
        self.remote_restart_hook: Callable[[str], Any] | None = None
        self.wake_listener: WakeWordListener | None = None
        self.last_wake_status: str = "음성 호출 대기"
        # v0.7.2: 보이스 폴백 1회 안내·서버 첫 음성 지연 기동 상태
        self.last_voice_notice: str = ""
        self._voice_fallback_active: bool = False
        self._last_server_retry_ts: float = 0.0
        self.server_retry_interval_sec: float = 30.0
        self._clock: Callable[[], float] = time.monotonic

    @property
    def app_version(self) -> str:
        if self._explicit_app_version:
            return self._explicit_app_version
        return effective_app_version(self.cfg.version)

    @staticmethod
    def _default_brain(cfg: AgentConfig) -> Brain:
        memory = LocalMemory(
            memory_dir=cfg.memory_dir,
            max_history=int(cfg.brain.get("max_history_messages", 20)),
            auto_summarize_after=int(cfg.brain.get("auto_summarize_after", 16)),
        )
        fb_limit = float(cfg.brain.get("fallback_api", {}).get("daily_cost_limit_usd", 0.5))
        tracker = DailyCostTracker(cfg.api_usage_file, fb_limit)
        skydive_handler = build_skydive_handler(
            cfg.raw,
            base_dir=cfg.base_dir,
            approvals=ApprovalQueue(cfg.pending_actions_file),
        )
        return Brain(cfg.brain, cfg.persona, memory, tracker, skydive_handler=skydive_handler)

    def _default_voice(self, cfg: AgentConfig) -> VoiceEngine:
        return VoiceEngine(
            cfg.voice,
            cfg.audio_output_dir,
            base_dir=cfg.base_dir,
            playback=self.playback,
            progress=self.progress,
        )

    def _remote_status_snapshot(self) -> dict[str, Any]:
        return {
            "version": self.app_version,
            "voice_status": self.last_voice_status,
            "badges": self.model_badges(),
            "remote_status": self.last_remote_status,
        }

    def _remote_say(self, text: str, play: bool) -> dict[str, Any]:
        if not bool(self.cfg.voice.get("enabled", True)):
            return {"spoken": False, "detail": "설정에 따라 음성 출력이 꺼져 있습니다."}
        self.ensure_server_for_speech()
        voice = self._voice_factory(self.cfg)
        res = voice.speak(text, play=play)
        if res.output_path and Path(res.output_path).exists():
            self.last_audio_path = Path(res.output_path)
        reason, notice = self._record_voice_result(res)
        return {
            "spoken": True,
            "adapter": res.adapter_name,
            "used_fallback": res.used_fallback,
            "played": res.played,
            "audio_file": str(res.output_path) if res.output_path else "",
            "detail": reason,
            "notice": notice,
        }

    def _remote_chat(self, text: str, speak: bool) -> dict[str, Any]:
        brain = self._brain_factory(self.cfg)
        try:
            reply = brain.chat(text)
        except BrainError as exc:
            return {"reply": f"[안내] {exc}", "provider": "error", "model": "", "voice_status": "응답 실패", "audio_file": ""}
        audio_file = ""
        voice_status = "음성 미요청"
        if speak and bool(self.cfg.voice.get("enabled", True)):
            try:
                voice = self._voice_factory(self.cfg)
                # 폰 리모컨 채팅은 PC 스피커 대신 폰에서 재생할 수 있도록 파일만 생성한다.
                res = voice.speak(reply.text, play=False)
                if res.output_path and Path(res.output_path).exists():
                    audio_file = str(res.output_path)
                    self.last_audio_path = Path(res.output_path)
                reason, _notice = self._record_voice_result(res)
                voice_status = f"{res.adapter_name} · {reason}"
            except Exception as exc:
                voice_status = f"음성 오류: {exc}"
        return {
            "reply": reply.text,
            "provider": reply.provider,
            "model": reply.model,
            "voice_status": voice_status,
            "audio_file": audio_file,
        }

    def _remote_update_restart_handler(self, message: str) -> None:
        """v0.9.1: 원격 agent.update가 임시 업데이터를 띄운 뒤 트레이 앱을 조용히 종료하도록 알린다."""
        hook = self.remote_restart_hook
        if callable(hook):
            try:
                hook(str(message or ""))
            except Exception:
                pass

    def start_remote_services(self) -> dict[str, bool]:
        started = {"job_watcher": False, "remote_api": False}
        jobs_cfg = self.cfg.remote_jobs if isinstance(self.cfg.remote_jobs, dict) else {}
        api_cfg = self.cfg.remote_api if isinstance(self.cfg.remote_api, dict) else {}

        if self.job_watcher is None and (bool(jobs_cfg.get("enabled", False)) or bool(api_cfg.get("enabled", False))):
            from aki_agent.remote_task import RemoteTaskRunner

            sk_cfg = self.cfg.raw.get("skydive") if isinstance(self.cfg.raw, dict) else {}
            loop_cfg = self.cfg.raw.get("agent_loop") if isinstance(self.cfg.raw, dict) else None
            task_runner = RemoteTaskRunner(
                self._brain_factory(self.cfg),
                progress=self.progress,
                max_prompt_chars=int(jobs_cfg.get("max_prompt_chars", 8000) or 8000),
                agent_loop_cfg=loop_cfg,
                base_dir=self.base_dir,
                screenshot_dir=(sk_cfg or {}).get("screenshot_dir") if isinstance(sk_cfg, dict) else None,
            )
            self.job_watcher = JobWatcher(
                jobs_cfg,
                base_dir=self.base_dir,
                status_provider=self._remote_status_snapshot,
                say_handler=self._remote_say,
                task_runner=task_runner,
                progress=self.progress,
                screenshot_dir=(sk_cfg or {}).get("screenshot_dir") if isinstance(sk_cfg, dict) else None,
                updater_cfg=dict(self.cfg.updater or {}),
                comfy_cfg=dict(self.cfg.comfyui or {}) if isinstance(getattr(self.cfg, "comfyui", None), dict) else None,
                restart_handler=self._remote_update_restart_handler,
            )
        if self.job_watcher is not None and bool(jobs_cfg.get("enabled", False)):
            try:
                started["job_watcher"] = self.job_watcher.start()
            except Exception as exc:
                self.last_remote_status = f"워처 시작 실패: {exc}"

        if self.remote_api is None and bool(api_cfg.get("enabled", False)):
            try:
                self.remote_api = RemoteAPIServer(
                    api_cfg,
                    base_dir=self.base_dir,
                    audio_dir=self.cfg.audio_output_dir,
                    job_watcher=self.job_watcher,
                    status_provider=self._remote_status_snapshot,
                    chat_handler=self._remote_chat,
                )
            except Exception as exc:
                self.last_remote_status = f"원격 API 설정 오류: {exc}"
        if self.remote_api is not None and bool(api_cfg.get("enabled", False)):
            try:
                url = self.remote_api.start()
                started["remote_api"] = True
                self.last_remote_status = f"리모컨 실행 중 ({url})"
            except Exception as exc:
                self.last_remote_status = f"리모컨 시작 실패: {exc}"

        if started["job_watcher"] and not started["remote_api"]:
            self.last_remote_status = "원격 작업 워처 실행 중"
        return started

    def stop_remote_services(self) -> None:
        if self.remote_api is not None:
            try:
                self.remote_api.stop()
            except Exception:
                pass
        if self.job_watcher is not None:
            try:
                self.job_watcher.stop()
            except Exception:
                pass

    def startup(self) -> ServerStatus:
        self.last_server_status = self.server.ensure_running()
        st = self.last_server_status
        if not st.running:
            self.last_voice_status = f"기본 목소리(edge_tts)로 동작: {st.message}"
        else:
            self._last_server_retry_ts = self._clock()
            self._voice_fallback_active = False
            self._persist_discovered_install_dir()
            gs = (self.cfg.voice or {}).get("gpt_sovits", {}) or {}
            pth = str(gs.get("sovits_weights_path", "") or "").strip()
            ckpt = str(gs.get("gpt_weights_path", "") or "").strip()
            if pth or ckpt:
                ok, wmsg = self._weights_applier(self.server.base_url, pth, ckpt)
                self.last_voice_status = wmsg if ok else f"가중치 오류: {wmsg}"
            else:
                self.last_voice_status = "GPT-SoVITS 준비됨 (가중치 경로 비어 있음 — 서버 기본 가중치 사용)"
        self.start_remote_services()
        return st

    def _apply_configured_weights(self) -> str:
        gs = (self.cfg.voice or {}).get("gpt_sovits", {}) or {}
        pth = str(gs.get("sovits_weights_path", "") or "").strip()
        ckpt = str(gs.get("gpt_weights_path", "") or "").strip()
        if not (pth or ckpt):
            return "지정된 가중치 경로가 없어 기존 서버 기본 가중치를 유지합니다."
        ok, wmsg = self._weights_applier(self.server.base_url, pth, ckpt)
        self.last_voice_status = wmsg if ok else f"가중치 오류: {wmsg}"
        return wmsg

    def ensure_server_for_speech(self, *, force: bool = False) -> ServerStatus | None:
        """v0.7.2: 첫 음성 호출 시 서버가 꺼져 있으면 auto_start 설정에 따라 지연 기동한다(스로틀)."""
        try:
            if self.server.is_healthy():
                return None
        except Exception:
            pass
        if not bool(getattr(self.server, "auto_start", False)):
            return None
        now = self._clock()
        if not force and (now - self._last_server_retry_ts) < float(self.server_retry_interval_sec):
            return None
        self._last_server_retry_ts = now
        st = self.server.ensure_running()
        self.last_server_status = st
        if st.running:
            self._last_server_retry_ts = self._clock()
            self._voice_fallback_active = False
            self._persist_discovered_install_dir()
            self._apply_configured_weights()
        return st

    def start_server_now(self, override: dict[str, Any] | None = None) -> ServerStatus:
        """설정 창 '서버 실행' 버튼: (저장 전 입력값도 반영해) GPT-SoVITS 서버를 지금 기동한다."""
        srv_cfg = dict((self.cfg.voice or {}).get("gpt_sovits", {}).get("server", {}) or {})
        if override:
            for k, v in override.items():
                if v is not None:
                    srv_cfg[k] = v
        self.server.update_config(srv_cfg)
        self._last_server_retry_ts = self._clock()
        st = self.server.ensure_running()
        self.last_server_status = st
        if st.running:
            self._persist_discovered_install_dir()
            wmsg = self._apply_configured_weights()
            if not str(wmsg or "").startswith("지정된 가중치"):
                self.last_voice_status = wmsg
            self._voice_fallback_active = False
        else:
            self.last_voice_status = f"기본 목소리(edge_tts)로 동작: {st.message}"
        return st

    def _persist_discovered_install_dir(self) -> None:
        """자동 탐지한 GPT-SoVITS 폴더를 config/agent.json에 한 번 저장해 다음 실행부터 바로 쓰게 한다."""
        discovered = str(getattr(self.server, "discovered_install_dir_raw", "") or "").strip()
        gs_now = (self.cfg.voice or {}).get("gpt_sovits", {}) or {}
        srv_now = gs_now.get("server", {}) or {}
        cfg_srv = str(srv_now.get("install_dir", "") or "").strip()
        if not discovered or cfg_srv:
            return
        cfg_path = self.base_dir / "config" / "agent.json"
        if not cfg_path.exists():
            return
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return
            voice = data.setdefault("voice", {})
            if not isinstance(voice, dict):
                return
            gs = voice.setdefault("gpt_sovits", {})
            if not isinstance(gs, dict):
                return
            srv = gs.setdefault("server", {})
            if not isinstance(srv, dict):
                return
            srv["install_dir"] = discovered
            cfg_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            self.cfg = load_config(base_dir=self.base_dir, ensure_dirs=True)
        except Exception:
            pass

    def server_diagnostics(self, settings: TraySettings | None = None) -> dict[str, Any]:
        """설정 창 음성 탭에 보여 줄 GPT-SoVITS 서버 상태·누락 경로 경고를 계산한다."""
        gs = (self.cfg.voice or {}).get("gpt_sovits", {}) or {}
        srv_cfg = dict((gs.get("server", {}) or {}))
        if settings is not None:
            srv_cfg.update(
                {
                    "install_dir": str(settings.server_install_dir or "").strip(),
                    "python_exe": str(settings.server_python_exe or "runtime/python.exe").strip(),
                    "yaml": str(settings.server_yaml or "GPT_SoVITS/configs/tts_infer.yaml").strip(),
                    "auto_start": bool(settings.server_auto_start),
                }
            )
        install_raw = str(srv_cfg.get("install_dir", "") or "").strip()
        install = Path(install_raw).expanduser() if install_raw else None
        discovered = ""
        if install is None or not install.exists():
            discovered = str(getattr(self.server, "discovered_install_dir_raw", "") or "").strip()
            if not discovered:
                discover_fn = getattr(self.server, "discover_install_dir", None)
                if callable(discover_fn):
                    try:
                        found_path = discover_fn()
                        discovered = str(found_path) if found_path else ""
                    except Exception:
                        discovered = ""
            if not discovered:
                try:
                    found = discover_gpt_sovits_dirs()
                except Exception:
                    found = []
                if found:
                    discovered = str(found[0])
        effective = Path(discovered) if discovered else install
        py_raw = str(srv_cfg.get("python_exe", "runtime/python.exe") or "runtime/python.exe").strip()
        py_abs = Path(py_raw).expanduser()
        py_candidates: list[Path] = []
        if py_abs.is_absolute():
            py_candidates.append(py_abs)
        elif effective is not None:
            py_candidates.append(effective / py_raw)
        if effective is not None:
            for rel in ("runtime/python.exe", "python.exe", ".venv/Scripts/python.exe", "venv/Scripts/python.exe", "runtime/python"):
                cand = effective / rel
                if cand not in py_candidates:
                    py_candidates.append(cand)
        py_ok = next((p for p in py_candidates if p.is_file()), None)
        yaml_raw = str(srv_cfg.get("yaml", "GPT_SoVITS/configs/tts_infer.yaml") or "GPT_SoVITS/configs/tts_infer.yaml").strip()
        yaml_path = (effective / yaml_raw) if (effective is not None and not Path(yaml_raw).is_absolute()) else Path(yaml_raw)
        try:
            healthy = bool(self.server.is_healthy())
        except Exception:
            healthy = False
        auto_start = bool(srv_cfg.get("auto_start", True))
        pth = str(gs.get("sovits_weights_path", "") or "").strip()
        ckpt = str(gs.get("gpt_weights_path", "") or "").strip()
        if settings is not None:
            # v0.7.3: None은 '이 호출에서 가중치 경로를 지정하지 않음' → config 값 유지.
            #        ""는 '명시적으로 비어 있음' → 빈 경로 경고를 낸다.
            if settings.sovits_weights_path is not None:
                pth = str(settings.sovits_weights_path).strip()
            if settings.gpt_weights_path is not None:
                ckpt = str(settings.gpt_weights_path).strip()
        warnings: list[str] = []
        if not healthy:
            if not auto_start:
                warnings.append("자동 기동(auto_start)이 꺼져 있습니다. 서버를 쓰려면 '시작 시 GPT-SoVITS API 서버 자동 기동'을 켜세요.")
            if effective is None:
                warnings.append("GPT-SoVITS 폴더(install_dir)가 비어 있습니다. '폴더 자동 찾기' 또는 '찾아보기'로 api_v2.py가 있는 폴더를 지정하세요.")
            elif not effective.exists():
                warnings.append(f"설정된 GPT-SoVITS 폴더가 없습니다: {effective}")
            elif not (effective / "api_v2.py").is_file():
                warnings.append(f"선택한 폴더에 api_v2.py가 없습니다: {effective}")
            if effective is not None and effective.exists() and py_ok is None:
                warnings.append(f"GPT-SoVITS Python 실행 파일을 찾을 수 없습니다(설정: {py_raw} / 후보: runtime/python.exe, python.exe).")
            if effective is not None and effective.exists() and not yaml_path.is_file():
                warnings.append(f"tts_infer.yaml을 찾을 수 없습니다: {yaml_path}")
        if not pth and not ckpt:
            warnings.append("학습 가중치(.pth/.ckpt) 경로가 비어 있어 서버 기본 가중치로 말합니다. 학습된 v3 목소리를 쓰려면 .pth와 .ckpt를 지정하세요.")
        for label, path_str in (("SoVITS (.pth)", pth), ("GPT (.ckpt)", ckpt)):
            if path_str and not Path(path_str).expanduser().is_file():
                warnings.append(f"{label} 파일이 없습니다: {path_str}")
        lines = [
            f"GPT-SoVITS 서버 상태: {'연결됨' if healthy else '꺼짐'} ({self.server.base_url})",
            f"설치 폴더: {install_raw or '(비어 있음)'}" + (f" → 자동 발견: {discovered}" if (discovered and not install_raw) else ""),
            f"Python 실행 파일: {py_ok if py_ok is not None else (effective / py_raw if effective is not None else py_raw)}",
            f"tts_infer.yaml: {yaml_path} ({'있음' if yaml_path.is_file() else '없음'})",
            f"자동 기동(auto_start): {'켜짐' if auto_start else '꺼짐'}",
        ]
        return {
            "healthy": healthy,
            "install_dir": install_raw,
            "discovered": discovered,
            "effective_dir": str(effective) if effective is not None else "",
            "python_exe": str(py_ok) if py_ok is not None else "",
            "lines": lines,
            "warnings": warnings,
            "text": "\n".join(lines + [f"⚠ {w}" for w in warnings]),
        }

    def _record_voice_result(self, res: Any) -> tuple[str, str]:
        """보이스 합성 결과의 표시 문구와 (상태 전환 시 1회만) 폴백 안내를 계산한다."""
        reason = summarize_fallback_reason_ko(res.detail, res.adapter_name, res.used_fallback)
        notice = ""
        if res.used_fallback:
            if not self._voice_fallback_active:
                self._voice_fallback_active = True
                notice = format_voice_fallback_notice_ko(reason, res.adapter_name)
        else:
            self._voice_fallback_active = False
        self.last_voice_notice = notice
        self.last_voice_status = reason if not res.used_fallback else f"폴백({res.adapter_name}): {reason}"
        return reason, notice

    def check_update_detailed(self) -> tuple[UpdateInfo | None, str]:
        """수동·자동 업데이트 확인: (UpdateInfo | None, 상태 안내 메시지)를 반환한다."""
        upd_cfg = self.cfg.updater or {}
        if not bool(upd_cfg.get("enabled", False)) or not str(upd_cfg.get("manifest_url", "")).strip():
            msg = "업데이트 채널이 꺼져 있거나 manifest_url이 비어 있습니다. 설정 창에서 입력해 주세요."
            self.last_update_status = msg
            return None, msg
        upd = self._update_checker(upd_cfg, self.app_version)
        if upd and upd.has_update:
            msg = f"새 버전 {upd.latest_version} 사용 가능 (현재 v{self.app_version})"
            self.last_update_status = msg
            return upd, msg
        msg = f"현재 최신 버전(v{self.app_version})입니다."
        self.last_update_status = msg
        return upd, msg

    def check_update_safe(self) -> UpdateInfo | None:
        try:
            upd, _ = self.check_update_detailed()
            return upd
        except Exception as exc:
            self.last_update_status = f"업데이트 확인 실패: {exc}"
            return None

    def perform_update_now(self, upd: UpdateInfo, is_frozen_exe: bool | None = None) -> dict[str, Any]:
        return self._update_performer(
            upd,
            self.base_dir,
            is_frozen_exe=is_frozen_exe,
            timeout_sec=float((self.cfg.updater or {}).get("timeout_sec", 60.0)),
            backup_dir_name=str((self.cfg.updater or {}).get("backup_dir", ".backup_prev")),
            progress=self.progress,
        )

    def reload_config(self) -> AgentConfig:
        self.cfg = load_config(base_dir=self.base_dir, ensure_dirs=True)
        gs_srv = (self.cfg.voice.get("gpt_sovits", {}) or {}).get("server", {}) or {}
        update_fn = getattr(self.server, "update_config", None)
        if callable(update_fn):
            update_fn(gs_srv)
        return self.cfg

    def apply_settings_weights(self, settings: TraySettings) -> tuple[bool, str]:
        if not self.server.is_healthy():
            return False, "서버가 꺼져 있어 설정 파일만 저장했습니다. 다음 기동 시 적용됩니다."
        ok, msg = self._weights_applier(
            self.server.base_url,
            settings.sovits_weights_path,
            settings.gpt_weights_path,
        )
        self.last_voice_status = msg if ok else f"가중치 오류: {msg}"
        return ok, msg

    def model_badges(self) -> dict[str, str]:
        return format_model_badges(self.cfg, self.last_voice_status)

    def tooltip_text(self) -> str:
        base = f"aki-agent v{self.app_version}\n{format_status_summary(self.cfg, self.last_voice_status)}"
        # v0.8.0: 실제 측정 기반 작업 진행률(작업 중일 때만 표시, 유휴면 없음)
        try:
            snap = self.progress.snapshot()
            line = snap.tooltip_line() if (snap.enabled and snap.state == STATE_BUSY) else ""
            if line:
                base += f"\n⏳ {line}"
        except Exception:
            pass
        if self.last_wake_status:
            base += f"\n음성 호출: {self.last_wake_status}"
        try:
            info = self.wake_input_device_info()
            dev_name = str(info.get("effective") or "").strip()
            if info.get("fell_back") and info.get("requested"):
                base += f"\n입력 장치: '{info['requested']}' 없음 → 시스템 기본 '{dev_name}' 사용"
            elif dev_name:
                base += f"\n입력 장치: {dev_name}"
            if info.get("warning"):
                base += f"\n⚠ {info['warning']}"
        except Exception:
            pass
        return base

    def pop_update_last_error(self) -> str:
        """v0.8.0: 지난 자동 업데이트 핸드오버 실패 메시지가 있으면 읽고 지운다(한 번만 알림)."""
        path = self.base_dir / ".update_last_error.json"
        try:
            if not path.is_file():
                return ""
            data = json.loads(path.read_text(encoding="utf-8"))
            path.unlink(missing_ok=True)
            if isinstance(data, dict):
                return str(data.get("message", "") or "").strip()
        except Exception:
            return ""
        return ""

    def stop_audio(self) -> bool:
        """현재 재생 중인 합성 음성을 즉시 중지한다."""
        stopped = self.playback.stop()
        if stopped:
            self.last_voice_status = "재생 중지됨"
        return stopped

    def replay_last_audio(self) -> tuple[bool, str]:
        """가장 최근 합성된 음성을 다시 재생한다."""
        path = self.last_audio_path
        if path is None or not Path(path).exists():
            return False, "다시 들을 최근 음성 파일이 아직 없어요."
        ok = self.playback.play(Path(path), blocking=True)
        if ok:
            return True, f"다시듣기 완료 ({Path(path).name})"
        return False, "음성 재생이 중지되었거나 로컬 플레이어를 실행할 수 없어요."

    def send_chat(self, text: str, speak: bool | None = None) -> tuple[str, str]:
        brain = self._brain_factory(self.cfg)
        try:
            reply = brain.chat(text)
        except BrainError as exc:
            return f"[안내] {exc}", "응답 실패"
        except Exception as exc:
            return f"[안내] 대화 처리 중 예기치 않은 오류가 발생했어요: {exc}", "응답 실패"

        meta_parts: list[str] = [f"{reply.provider}:{reply.model}" if reply.model else reply.provider]
        use_speak = (
            bool(self.cfg.voice.get("enabled", True))
            if speak is None
            else (speak and bool(self.cfg.voice.get("enabled", True)))
        )
        if use_speak:
            try:
                voice = self._voice_factory(self.cfg)
                res = voice.speak(reply.text, play=True)
                if res.output_path and Path(res.output_path).exists():
                    self.last_audio_path = Path(res.output_path)
                reason, notice = self._record_voice_result(res)
                meta_parts.append(f"{res.adapter_name} · {reason} (재생={res.played})")
            except Exception as exc:
                self.last_voice_status = f"음성 오류: {exc}"
                meta_parts.append(f"음성 오류: {exc}")
        return reply.text, " | ".join(meta_parts)

    def test_voice(self, sample_text: str = "안녕하세요, 아키예요. 목소리 테스트 중이에요.") -> str:
        if not bool(self.cfg.voice.get("enabled", True)):
            return "설정에 따라 목소리 출력이 꺼져 있어요."
        self.ensure_server_for_speech()
        voice = self._voice_factory(self.cfg)
        res = voice.speak(sample_text, play=True)
        if res.output_path and Path(res.output_path).exists():
            self.last_audio_path = Path(res.output_path)
        reason, notice = self._record_voice_result(res)
        extra = f" / {notice}" if notice else ""
        return f"완료: {res.adapter_name} / {reason} / fallback={res.used_fallback} / 재생={res.played}{extra}"

    # --- v0.7.0 '아키야' 호출어·팝업 ---

    @property
    def wake_config(self) -> WakeWordConfig:
        """현재 설정의 `wake_word` 섹션(없으면 안전한 기본값)."""
        return wake_config_from_agent(self.cfg)

    def wake_input_device_info(self, devices: list[AudioInputDevice] | None = None) -> dict[str, Any]:
        """현재 설정·실행 중 리스너 기준 입력 장치 요약(표시 이름·폴백·되돌림 장치 경고)."""
        wcfg = self.wake_config
        requested = str(wcfg.input_device or "").strip()
        devs = list(devices) if devices is not None else list_audio_input_devices()
        effective, fell_back = resolve_input_device_name(requested, devs)
        listener = self.wake_listener
        active = str(getattr(listener, "active_device_name", "") or "").strip() if listener is not None else ""
        name = active or effective or requested
        return {
            "requested": requested,
            "effective": name,
            "fell_back": bool(fell_back and devs and not active),
            "warning": loopback_device_warning(name),
        }

    def speak_for_wake(self, text: str) -> str:
        """호출 응답 멘트·대화 응답을 현재 TTS(GPT-SoVITS v3 우선, 폴백 edge_tts)로 재생한다(블로킹)."""
        spoken = str(text or "").strip()
        self.last_voice_notice = ""
        if not spoken:
            return ""
        if not bool(self.cfg.voice.get("enabled", True)):
            self.last_wake_status = "음성 출력 꺼짐(텍스트만 표시)"
            self.last_voice_status = "음성 출력 꺼짐"
            return ""
        voice = self._voice_factory(self.cfg)
        self.ensure_server_for_speech()
        res = voice.speak(spoken, play=True)
        if res.output_path and Path(res.output_path).exists():
            self.last_audio_path = Path(res.output_path)
        reason, notice = self._record_voice_result(res)
        if notice:
            self.last_wake_status = notice
        return reason

    def wake_chat_text(self, text: str) -> str:
        """팝업 대화용: Brain 응답 텍스트만 반환한다(음성은 에코 방지 pause/resume과 함께 WakeConversation이 재생)."""
        reply, _note = self.send_chat(text, speak=False)
        return reply

    def create_wake_listener(
        self,
        on_result: Callable[[str, str | None], None],
        on_error: Callable[[str], None] | None = None,
        *,
        audio_factory: Callable[[], Any] | None = None,
        stt_backend: Any = None,
        stt_status: str = "",
    ) -> tuple[WakeWordListener | None, str]:
        """현재 설정으로 백그라운드 호출어 리스너를 만든다(시작은 호출한 쪽에서 start()).

        호출어가 꺼져 있거나 STT 엔진이 없으면 크래시 없이 (None, 안내문)을 반환한다.
        """
        wcfg = self.wake_config
        if not wcfg.enabled:
            self.wake_listener = None
            self.last_wake_status = "음성 호출 꺼짐"
            return None, "음성 호출이 설정에서 꺼져 있습니다 (wake_word.enabled=false)."
        if stt_backend is None:
            stt_backend, stt_status = build_stt_backend(wcfg)
        if stt_backend is None:
            self.wake_listener = None
            self.last_wake_status = stt_status or "[WARN] 마이크 호출(STT): 사용 가능한 STT 엔진이 없습니다."
            return None, self.last_wake_status
        listener = WakeWordListener(
            wcfg,
            on_result=on_result,
            stt_backend=stt_backend,
            audio_factory=audio_factory,
            on_error=on_error,
            stt_status=stt_status,
        )
        self.wake_listener = listener
        device_note = wcfg.input_device or "시스템 기본"
        self.last_wake_status = stt_status or f"호출어 리스너 준비됨 (STT={listener.stt_backend_name}, 입력={device_note})"
        return listener, self.last_wake_status

    def stop_wake_listener(self) -> None:
        listener = self.wake_listener
        self.wake_listener = None
        if listener is not None:
            try:
                listener.stop()
            except Exception:
                pass

    def set_wake_word_enabled(self, enabled: bool) -> Path:
        """트레이 메뉴 토글: wake_word.enabled만 저장하고 설정을 다시 불러온다."""
        path = save_wake_word_enabled(self.base_dir, enabled)
        self.reload_config()
        self.last_wake_status = "음성 호출 켜짐" if enabled else "음성 호출 꺼짐"
        return path

    def run_env_check(self) -> str:
        try:
            from aki_agent.env_check import format_env_report

            return format_env_report(base_dir=self.base_dir)
        except Exception:
            script = self.base_dir / "check_env.py"
            if not script.exists():
                return "check_env.py 파일을 찾을 수 없습니다."
            if getattr(sys, "frozen", False):
                return "환경 점검 모듈을 불러오지 못했습니다."
            proc = subprocess.run(
                [sys.executable, str(script)],
                cwd=str(self.base_dir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                check=False,
            )
            return (proc.stdout + "\n" + proc.stderr).strip()

    def shutdown(self) -> bool:
        self.stop_wake_listener()
        self.stop_remote_services()
        self.playback.stop()
        if self.server.stop_on_exit:
            return self.server.stop()
        return False


def _create_default_icon(busy: bool = False):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen, QPixmap

    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor("#2B5B9E"))
    painter.setPen(QColor("#F4D35E"))
    painter.drawEllipse(6, 6, 52, 52)
    if busy:
        # v0.8.0: 작업 중이면 바깥에 주황 링을 둘러 트레이 아이콘만 봐도 '작업 중'임을 알 수 있게 한다.
        pen = QPen(QColor("#F59E0B"))
        pen.setWidth(5)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(3, 3, 58, 58)
    painter.setPen(QColor("#FFFFFF"))
    font = QFont("Malgun Gothic", 26, QFont.Weight.Bold)
    painter.setFont(font)
    painter.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, "A")
    painter.end()
    return QIcon(pix)


def run_tray_app(base_dir: Path | None = None) -> int:
    """콘솔 창 없는 PySide6 시스템 트레이 앱 실행."""
    try:
        from PySide6.QtCore import QObject, Qt, QTimer, Signal
        from PySide6.QtGui import QAction, QTextCursor
        from PySide6.QtWidgets import (
            QApplication,
            QCheckBox,
            QComboBox,
            QDialog,
            QFileDialog,
            QFormLayout,
            QHBoxLayout,
            QLabel,
            QLineEdit,
            QMenu,
            QMessageBox,
            QPlainTextEdit,
            QProgressBar,
            QPushButton,
            QSystemTrayIcon,
            QTabWidget,
            QTextEdit,
            QVBoxLayout,
            QWidget,
        )
    except ImportError as exc:
        print(
            "[오류] 트레이 앱 실행에 PySide6가 필요합니다. "
            "install.bat 또는 pip install PySide6 실행 후 다시 시도하세요.\n"
            f"상세: {exc}"
        )
        return 1

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("aki-agent")

    controller = TrayController(base_dir=base_dir)
    icon = _create_default_icon()
    tray = QSystemTrayIcon(icon, app)
    tray.setToolTip(controller.tooltip_text())

    class _ChatInputEdit(QPlainTextEdit):
        send_requested = Signal()

        def keyPressEvent(self, event):  # noqa: N802
            key = event.key()
            mods = event.modifiers()
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (mods & Qt.KeyboardModifier.ShiftModifier):
                event.accept()
                self.send_requested.emit()
                return
            super().keyPressEvent(event)

    class Bridge(QObject):
        notify = Signal(str, str)
        server_ready = Signal(str)
        chat_reply = Signal(str, str)
        audio_status = Signal(str)
        update_found = Signal(object)
        update_done = Signal(bool, str, bool)
        voice_notice = Signal(str)
        wake_show = Signal()
        wake_hide = Signal()
        wake_state = Signal(str, str)
        wake_user_text = Signal(str)
        wake_assistant_text = Signal(str)
        wake_notice = Signal(str)
        wake_alert = Signal(str)
        wake_startup = Signal()
        progress_changed = Signal(object)

    bridge = Bridge()
    update_lock = threading.Lock()
    update_busy = {"active": False}
    chat_busy = {"active": False}

    def _quit():
        try:
            controller.progress.unsubscribe(_on_progress_signal)
        except Exception:
            pass
        controller.shutdown()
        tray.hide()
        app.quit()

    # v0.9.1: 원격 agent.update가 핸드오버를 띄우면 알림을 잠깐 보여 준 뒤 앱을 조용히 종료한다.
    controller.remote_restart_hook = lambda msg: bridge.update_done.emit(True, msg, True)

    def _on_progress_signal(snap: ProgressSnapshot):
        # 임의의 워커 스레드에서 불릴 수 있으므로 Qt 시그널로 메인 스레드에 넘긴다.
        bridge.progress_changed.emit(snap)

    def _run_update_worker(upd: UpdateInfo):
        with update_lock:
            if update_busy["active"]:
                bridge.notify.emit("aki-agent 업데이트", "이미 업데이트가 진행 중입니다.")
                return
            update_busy["active"] = True

        def _worker():
            try:
                res = controller.perform_update_now(upd)
                mode = res.get("mode", "")
                if mode == "up_to_date":
                    bridge.update_done.emit(True, str(res.get("message", "이미 최신 버전입니다.")), False)
                elif mode == "staged_for_launcher":
                    handover = res.get("handover") if isinstance(res.get("handover"), dict) else {}
                    spawned = bool(handover.get("spawned", True))
                    if spawned:
                        bridge.update_done.emit(
                            True,
                            str(
                                res.get(
                                    "message",
                                    f"v{upd.latest_version} 업데이트를 준비했어요. 앱을 종료하고 업데이트합니다. 자동으로 다시 켜집니다.",
                                )
                            ),
                            True,
                        )
                    else:
                        bridge.update_done.emit(
                            False,
                            str(
                                res.get(
                                    "message",
                                    f"v{upd.latest_version} 업데이트를 준비했지만 자동 업데이터를 시작하지 못했어요.",
                                )
                            ),
                            False,
                        )
                elif res.get("requires_exit"):
                    bridge.update_done.emit(
                        True,
                        f"{upd.latest_version} 업데이트를 시작합니다. 앱이 종료된 뒤 자동 교체·재실행됩니다.",
                        True,
                    )
                else:
                    bridge.update_done.emit(
                        True,
                        f"{upd.latest_version} 업데이트 적용 완료 ({res.get('applied_count', 0)}개 파일). 앱을 다시 시작하면 반영됩니다.",
                        False,
                    )
            except Exception as exc:
                bridge.update_done.emit(False, f"업데이트 실패: {exc}", False)
            finally:
                with update_lock:
                    update_busy["active"] = False

        threading.Thread(target=_worker, daemon=True).start()

    def _on_update_found(upd_obj: object):
        upd = upd_obj if isinstance(upd_obj, UpdateInfo) else None
        if upd is None or not upd.has_update:
            return
        ver_label = upd.latest_version if str(upd.latest_version).startswith("v") else f"v{upd.latest_version}"
        if bool((controller.cfg.updater or {}).get("auto_apply", False)):
            tray.showMessage("aki-agent 자동 업데이트", f"새 버전 {ver_label} 다운로드·적용을 시작합니다.", icon, 4000)
            _run_update_worker(upd)
            return
        ans = QMessageBox.question(
            None,
            "aki-agent 업데이트",
            f"새 버전 {ver_label}이(가) 있습니다 (현재 v{upd.current_version}).\n"
            "지금 다운로드 및 업데이트할까요?\n"
            "(config/agent.json · memory · outputs는 보존됩니다)",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            _run_update_worker(upd)

    def _on_update_done(ok: bool, msg: str, should_exit: bool):
        title = "aki-agent 업데이트 완료" if ok else "aki-agent 업데이트 오류"
        tray.showMessage(title, msg, icon, 6000)
        if should_exit:
            # 알림이 잠깐 보이고 임시 업데이터가 PID 종료를 감지할 시간을 준 뒤 조용히 종료한다.
            QTimer.singleShot(1800, _quit)

    def _manual_check_update():
        def _worker():
            try:
                upd, msg = controller.check_update_detailed()
            except UpdateError as exc:
                bridge.notify.emit("aki-agent 업데이트 오류", str(exc))
                return
            except Exception as exc:
                bridge.notify.emit("aki-agent 업데이트 오류", f"확인 실패: {exc}")
                return
            if upd and upd.has_update:
                bridge.update_found.emit(upd)
            else:
                bridge.notify.emit("aki-agent 업데이트 확인", msg)

        threading.Thread(target=_worker, daemon=True).start()

    # 대화 창
    chat_dlg = QDialog()
    chat_dlg.setWindowTitle(f"아키와 대화하기 (aki-agent v{controller.app_version})")
    chat_dlg.resize(580, 500)
    chat_layout = QVBoxLayout(chat_dlg)

    badge_row = QHBoxLayout()
    badge_style = (
        "background-color:#EEF2FF; color:#1E3A8A; border:1px solid #C7D2FE; "
        "border-radius:10px; padding:2px 8px; font-size:11px;"
    )
    badge_voice_style = (
        "background-color:#ECFDF5; color:#065F46; border:1px solid #A7F3D0; "
        "border-radius:10px; padding:2px 8px; font-size:11px;"
    )
    lbl_badge_pth = QLabel()
    lbl_badge_ckpt = QLabel()
    lbl_badge_wav = QLabel()
    lbl_badge_voice = QLabel()
    for lbl in (lbl_badge_pth, lbl_badge_ckpt, lbl_badge_wav):
        lbl.setStyleSheet(badge_style)
        badge_row.addWidget(lbl)
    lbl_badge_voice.setStyleSheet(badge_voice_style)
    badge_row.addWidget(lbl_badge_voice)
    badge_row.addStretch(1)

    chat_log = QTextEdit()
    chat_log.setReadOnly(True)
    chat_log.setPlaceholderText("아키에게 말을 걸어 보세요.")

    chat_status_lbl = QLabel("준비됨")
    chat_status_lbl.setStyleSheet("color:#4B5563; font-size:12px; padding:2px 0;")

    voice_ctrl_row = QHBoxLayout()
    speak_cb = QCheckBox("응답을 목소리로 재생")
    speak_cb.setChecked(bool(controller.cfg.voice.get("enabled", True)))
    btn_stop_audio = QPushButton("재생 중지")
    btn_replay_audio = QPushButton("다시듣기")
    btn_replay_audio.setEnabled(False)
    voice_ctrl_row.addWidget(speak_cb)
    voice_ctrl_row.addStretch(1)
    voice_ctrl_row.addWidget(btn_replay_audio)
    voice_ctrl_row.addWidget(btn_stop_audio)

    chat_input = _ChatInputEdit()
    chat_input.setPlaceholderText("메시지를 입력하세요 (Enter 전송 / Shift+Enter 줄바꿈)...")
    chat_input.setMinimumHeight(56)
    chat_input.setMaximumHeight(110)
    send_btn = QPushButton("보내기")
    send_btn.setMinimumHeight(56)
    input_row = QHBoxLayout()
    input_row.addWidget(chat_input, 1)
    input_row.addWidget(send_btn)

    chat_layout.addLayout(badge_row)
    chat_layout.addWidget(chat_log, 1)
    chat_layout.addWidget(chat_status_lbl)
    chat_layout.addLayout(voice_ctrl_row)
    chat_layout.addLayout(input_row)

    def _scroll_chat_bottom():
        chat_log.moveCursor(QTextCursor.MoveOperation.End)
        sb = chat_log.verticalScrollBar()
        if sb is not None:
            sb.setValue(sb.maximum())
        chat_log.ensureCursorVisible()

    def _refresh_status_views():
        tray.setToolTip(controller.tooltip_text())
        badges = controller.model_badges()
        lbl_badge_pth.setText(f".pth: {badges['pth']}")
        lbl_badge_ckpt.setText(f".ckpt: {badges['ckpt']}")
        lbl_badge_wav.setText(f".wav: {badges['wav']}")
        lbl_badge_voice.setText(f"보이스: {badges['voice_status']}")
        btn_replay_audio.setEnabled(
            controller.last_audio_path is not None and Path(controller.last_audio_path).exists()
        )

    _refresh_status_views()

    def _on_send():
        if chat_busy["active"]:
            return
        msg = chat_input.toPlainText().strip()
        if not msg:
            return
        chat_busy["active"] = True
        chat_input.clear()
        send_btn.setEnabled(False)
        want_speak = speak_cb.isChecked()
        chat_status_lbl.setText("아키가 생각 중이에요..." + (" (응답 후 음성 합성)" if want_speak else ""))
        chat_log.append(format_chat_bubble_html("user", msg))
        _scroll_chat_bottom()

        def _worker():
            try:
                reply, vnote = controller.send_chat(msg, speak=want_speak)
                bridge.chat_reply.emit(reply, vnote)
            except Exception as exc:
                bridge.chat_reply.emit(f"[안내] 대화 처리 중 오류가 발생했어요: {exc}", "오류")

        threading.Thread(target=_worker, daemon=True).start()

    def _append_reply(reply: str, vnote: str):
        chat_busy["active"] = False
        send_btn.setEnabled(True)
        chat_status_lbl.setText("준비됨")
        chat_log.append(format_chat_bubble_html("assistant", reply, vnote))
        _scroll_chat_bottom()
        _refresh_status_views()
        chat_input.setFocus()

    def _on_stop_audio():
        stopped = controller.stop_audio()
        chat_status_lbl.setText("음성 재생을 중지했어요." if stopped else "현재 재생 중인 음성이 없어요.")
        _refresh_status_views()

    def _on_replay_audio():
        if controller.last_audio_path is None or not Path(controller.last_audio_path).exists():
            chat_status_lbl.setText("다시 들을 최근 음성이 아직 없어요.")
            return
        chat_status_lbl.setText("최근 음성을 다시 재생 중이에요...")

        def _worker():
            _, msg = controller.replay_last_audio()
            bridge.audio_status.emit(msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_audio_status(msg: str):
        chat_status_lbl.setText(msg)
        _refresh_status_views()

    bridge.chat_reply.connect(_append_reply)
    bridge.audio_status.connect(_on_audio_status)
    send_btn.clicked.connect(_on_send)
    chat_input.send_requested.connect(_on_send)
    btn_stop_audio.clicked.connect(_on_stop_audio)
    btn_replay_audio.clicked.connect(_on_replay_audio)

    # --- v0.7.0 '아키야' 호출어 · 미니 팝업 ---
    wake_popup = create_wake_popup(base_dir=controller.base_dir)
    wake_popup.hide()
    wake_rt: dict[str, Any] = {"conversation": None, "listener": None, "stt_status": "", "pinned": False}

    def _on_wake_transcript(text: str, phrase):
        conv = wake_rt.get("conversation")
        if conv is not None:
            conv.handle_speech(text, phrase)

    def _on_wake_listener_error(msg: str):
        controller.last_wake_status = str(msg)
        bridge.wake_notice.emit(str(msg))
        bridge.wake_alert.emit(str(msg))

    def _wake_speak(text: str) -> None:
        """v0.7.2: 호출 팝업 음성 재생 래퍼 — 폴백이 새로 시작되면 팝업·트레이에 1회 알린다."""
        controller.speak_for_wake(text)
        note = str(getattr(controller, "last_voice_notice", "") or "")
        if note:
            bridge.voice_notice.emit(note)

    def _build_wake_conversation(listener):
        wcfg = controller.wake_config
        conv = WakeConversation(
            wcfg,
            speak_fn=_wake_speak,
            think_fn=controller.wake_chat_text,
            listener=listener,
            stop_speaking_fn=controller.stop_audio,
            on_show=lambda: bridge.wake_show.emit(),
            on_hide=lambda: bridge.wake_hide.emit(),
            on_state=lambda state, label: bridge.wake_state.emit(state, label),
            on_user_text=lambda text: bridge.wake_user_text.emit(text),
            on_assistant_text=lambda text: bridge.wake_assistant_text.emit(text),
            on_notice=lambda text: bridge.wake_notice.emit(text),
            on_error=lambda text: bridge.wake_notice.emit(text),
        )
        conv.set_pinned(bool(wake_rt.get("pinned", False)))
        return conv

    def _stop_wake_runtime():
        conv = wake_rt.get("conversation")
        listener = wake_rt.get("listener")
        wake_rt["listener"] = None
        if listener is not None:
            try:
                listener.stop()
            except Exception:
                pass
        if conv is not None and getattr(conv, "visible", False):
            try:
                conv.hide_manual("auto")
            except Exception:
                pass
        wake_rt["conversation"] = None
        controller.wake_listener = None
        wake_popup.hide_popup()

    def _start_wake_runtime(*, notify_missing: bool = False):
        _stop_wake_runtime()
        wcfg = controller.wake_config
        wake_rt["pinned"] = False
        wake_popup.set_pinned(False)
        if not wcfg.enabled:
            controller.last_wake_status = "음성 호출 꺼짐"
            controller.wake_listener = None
            _refresh_status_views()
            return
        listener, stt_msg = controller.create_wake_listener(
            _on_wake_transcript,
            on_error=_on_wake_listener_error,
        )
        conv = _build_wake_conversation(listener)
        wake_rt["conversation"] = conv
        wake_rt["listener"] = listener
        wake_rt["stt_status"] = stt_msg
        if listener is None:
            controller.last_wake_status = stt_msg
            if notify_missing:
                tray.showMessage("aki-agent 음성 호출", stt_msg, icon, 7000)
            _refresh_status_views()
            return
        ok, msg = listener.start()
        controller.last_wake_status = msg if ok else f"[WARN] {msg}"
        if not ok and notify_missing:
            tray.showMessage("aki-agent 음성 호출", msg, icon, 7000)
        _refresh_status_views()

    def _ensure_wake_conversation():
        conv = wake_rt.get("conversation")
        if conv is None:
            conv = _build_wake_conversation(None)
            wake_rt["conversation"] = conv
        return conv

    def _wake_open_popup():
        conv = _ensure_wake_conversation()
        if not conv.open_manual():
            wake_popup.show_popup()

    def _wake_call_test():
        conv = _ensure_wake_conversation()
        listener = wake_rt.get("listener")
        started = conv.handle_wake("아키야")
        if not started:
            wake_popup.show_popup()
            bridge.wake_notice.emit('“아키야” 호출 테스트: 이미 응답 중이거나 팝업이 열려 있어요.')
            return
        if listener is None:
            bridge.wake_notice.emit("질문 듣기는 비활성 — STT 엔진을 설치하면 마이크 질문도 들을 수 있어요")
            tray.showMessage(
                "aki-agent 음성 호출 테스트",
                format_wake_test_notice(False),
                icon,
                7000,
            )
            return
        dev_name = str(getattr(listener, "active_device_name", "") or "") or str(controller.wake_config.input_device or "")
        bridge.wake_notice.emit("호출 테스트: 응답 멘트 재생 후 듣는 중으로 전환돼요.")
        tray.showMessage(
            "aki-agent 음성 호출 테스트",
            format_wake_test_notice(True, dev_name),
            icon,
            6000,
        )

    def _on_wake_pin(checked: bool):
        wake_rt["pinned"] = bool(checked)
        wake_popup.set_pinned(bool(checked))
        conv = wake_rt.get("conversation")
        if conv is not None:
            conv.set_pinned(bool(checked))

    bridge.wake_show.connect(lambda: (wake_popup.set_pinned(bool(wake_rt.get("pinned", False))), wake_popup.show_popup()))
    bridge.wake_hide.connect(wake_popup.hide_popup)
    bridge.wake_state.connect(wake_popup.set_state)
    bridge.wake_assistant_text.connect(wake_popup.set_assistant_text)
    bridge.wake_notice.connect(wake_popup.set_notice)
    bridge.wake_alert.connect(
        lambda msg: (_refresh_status_views(), tray.showMessage("aki-agent 음성 호출", msg, icon, 7000))
    )
    bridge.voice_notice.connect(
        lambda msg: (
            wake_popup.set_notice(msg),
            _refresh_status_views(),
            tray.showMessage("aki-agent 목소리 안내", msg, icon, 7000),
        )
    )
    bridge.wake_startup.connect(lambda: _start_wake_runtime(notify_missing=True))

    # v0.7.3: 팝업의 '🎙️ 말하기' 버튼 제거에 따라 mic_clicked 연결도 삭제
    wake_popup.open_chat_clicked.connect(lambda: (chat_dlg.show(), chat_dlg.raise_(), chat_dlg.activateWindow()))
    wake_popup.pin_toggled.connect(_on_wake_pin)
    wake_popup.close_clicked.connect(lambda: _ensure_wake_conversation().hide_manual("user"))

    # --- v0.8.0 실제 측정 기반 진행률 표시(트레이 아이콘·툴팁 · 미니 진행 카드 · 호출 팝업 상태 영역) ---
    icon_busy = _create_default_icon(busy=True)
    progress_card = create_progress_card()
    progress_card.hide()

    def _apply_progress(snap: ProgressSnapshot):
        try:
            if snap.enabled and snap.state == STATE_BUSY:
                tray.setIcon(icon_busy)
                wake_popup.set_progress(snap.percent, snap.headline())
            else:
                tray.setIcon(icon)
                wake_popup.clear_progress()
            progress_card.apply_snapshot(snap)
            tray.setToolTip(controller.tooltip_text())
        except Exception:
            pass

    bridge.progress_changed.connect(_apply_progress)
    controller.progress.subscribe(_on_progress_signal)

    # 설정 창 (보이스·가중치 찾아보기 5종 / 하이브리드 LLM / 자동 업데이트)
    def _open_settings():
        st = load_tray_settings(controller.cfg)
        dlg = QDialog()
        dlg.setWindowTitle(f"aki-agent v{controller.app_version} 설정")
        dlg.resize(680, 640)
        root_lay = QVBoxLayout(dlg)

        lbl_status = QLabel(format_status_summary(controller.cfg, controller.last_voice_status))
        lbl_status.setWordWrap(True)
        lbl_status.setStyleSheet("color:#2B5B9E; font-weight:bold; padding:4px;")
        root_lay.addWidget(lbl_status)

        tabs = QTabWidget()

        # --- 탭 1: 보이스 · GPT-SoVITS ---
        voice_tab = QWidget()
        voice_form = QFormLayout(voice_tab)

        cb_voice = QCheckBox("목소리 사용 (TTS 전체)")
        cb_voice.setChecked(st.voice_enabled)
        cb_gs = QCheckBox("GPT-SoVITS 우선 사용 (실패 시 edge_tts 폴백)")
        cb_gs.setChecked(st.gpt_sovits_enabled)
        cb_auto = QCheckBox("시작 시 GPT-SoVITS API 서버 자동 기동")
        cb_auto.setChecked(st.server_auto_start)
        cb_play = QCheckBox("대화 응답 자동 재생")
        cb_play.setChecked(st.auto_play)

        def _file_row(initial: str, title: str, filt: str):
            edit = QLineEdit(initial)
            btn = QPushButton("찾아보기")

            def _browse():
                start_dir = str(Path(edit.text().strip()).parent) if edit.text().strip() else ""
                selected, _ = QFileDialog.getOpenFileName(dlg, title, start_dir, filt)
                if selected:
                    edit.setText(selected)

            btn.clicked.connect(_browse)
            row = QHBoxLayout()
            row.addWidget(edit)
            row.addWidget(btn)
            return edit, row

        ed_dir = QLineEdit(st.server_install_dir)
        btn_dir = QPushButton("찾아보기")

        def _browse_dir():
            selected = QFileDialog.getExistingDirectory(dlg, "GPT-SoVITS 폴더 선택", ed_dir.text().strip())
            if selected:
                ed_dir.setText(selected)

        btn_dir.clicked.connect(_browse_dir)
        row_dir = QHBoxLayout()
        row_dir.addWidget(ed_dir)
        row_dir.addWidget(btn_dir)

        ed_py = QLineEdit(st.server_python_exe)
        ed_yaml, row_yaml = _file_row(st.server_yaml, "tts_infer.yaml 선택", "YAML (*.yaml *.yml);;All (*.*)")
        ed_pth, row_pth = _file_row(st.sovits_weights_path, "SoVITS 가중치(.pth) 선택", "SoVITS Weights (*.pth);;All (*.*)")
        ed_ckpt, row_ckpt = _file_row(st.gpt_weights_path, "GPT 가중치(.ckpt) 선택", "GPT Weights (*.ckpt);;All (*.*)")
        ed_ref, row_ref = _file_row(st.ref_audio_path, "레퍼런스 음성(.wav/.mp3) 선택", "Audio (*.wav *.mp3);;All (*.*)")

        cmb_split = QComboBox()
        cmb_split.addItems(["cut1", "cut0", "cut2", "cut3", "cut4", "cut5"])
        cmb_split.setCurrentText(st.text_split_method)
        ed_temp = QLineEdit(str(_normalize_temperature(st.temperature)))

        voice_form.addRow(cb_voice)
        voice_form.addRow(cb_gs)
        voice_form.addRow(cb_auto)
        voice_form.addRow(cb_play)
        voice_form.addRow("GPT-SoVITS 폴더", row_dir)
        voice_form.addRow("Python 실행 파일", ed_py)
        voice_form.addRow("tts_infer.yaml", row_yaml)
        voice_form.addRow("SoVITS (.pth)", row_pth)
        voice_form.addRow("GPT (.ckpt)", row_ckpt)
        voice_form.addRow("레퍼런스 음성", row_ref)
        voice_form.addRow("문장 분할(split)", cmb_split)
        voice_form.addRow("temperature", ed_temp)

        # --- v0.7.2: GPT-SoVITS 서버 상태·자동 기동 진단 + 폴더 자동 찾기 / 지금 서버 실행 ---
        lbl_srv_status = QLabel("")
        lbl_srv_status.setWordWrap(True)
        lbl_srv_status.setStyleSheet(
            "color:#1F2937; font-size:11px; background:#F8FAFC; border:1px solid #E2E8F0; "
            "border-radius:6px; padding:6px 8px;"
        )
        lbl_srv_warn = QLabel("")
        lbl_srv_warn.setWordWrap(True)
        lbl_srv_warn.setStyleSheet(
            "background-color:#FEF3C7; color:#92400E; border:1px solid #F59E0B; "
            "border-radius:6px; padding:6px 8px; font-size:11px;"
        )
        lbl_srv_warn.setVisible(False)
        btn_find_dir = QPushButton("폴더 자동 찾기")
        btn_start_srv = QPushButton("서버 실행")
        btn_start_srv.setToolTip("지금 GPT-SoVITS API 서버를 켜고 학습된 목소리로 말할 수 있게 합니다")
        srv_btn_row = QHBoxLayout()
        srv_btn_row.addWidget(btn_find_dir)
        srv_btn_row.addWidget(btn_start_srv)
        srv_btn_row.addStretch(1)

        def _server_settings_from_fields() -> TraySettings:
            # v0.7.3: 가중치 경로(.pth/.ckpt)까지 실제 입력값을 넘겨야
            # '경로가 비어 있어 서버 기본 가중치로 말합니다' 거짓 경고가 뜨지 않는다.
            return TraySettings(
                server_auto_start=cb_auto.isChecked(),
                server_install_dir=ed_dir.text().strip(),
                server_python_exe=ed_py.text().strip() or "runtime/python.exe",
                server_yaml=ed_yaml.text().strip() or "GPT_SoVITS/configs/tts_infer.yaml",
                sovits_weights_path=ed_pth.text().strip(),
                gpt_weights_path=ed_ckpt.text().strip(),
            )

        def _refresh_server_status(quiet: bool = True) -> dict[str, Any]:
            diag = controller.server_diagnostics(_server_settings_from_fields())
            lbl_srv_status.setText(diag["text"])
            warns = diag["warnings"]
            lbl_srv_warn.setText("\n".join(f"⚠ {w}" for w in warns))
            lbl_srv_warn.setVisible(bool(warns))
            return diag

        for _edit in (ed_dir, ed_py, ed_yaml, ed_pth, ed_ckpt):
            _edit.editingFinished.connect(lambda: _refresh_server_status())

        def _auto_find_dir():
            try:
                found = discover_gpt_sovits_dirs()
            except Exception:
                found = []
            if found:
                ed_dir.setText(str(found[0]))
                _refresh_server_status()
                QMessageBox.information(dlg, "GPT-SoVITS 폴더", f"GPT-SoVITS 폴더를 자동으로 찾았습니다:\n{found[0]}")
            else:
                QMessageBox.information(
                    dlg,
                    "GPT-SoVITS 폴더",
                    "일반적인 위치(다운로드·바탕화면·문서·C:/D:/E:)에서 api_v2.py가 있는 GPT-SoVITS 폴더를 찾지 못했어요.\n'찾아보기'로 직접 선택해 주세요.",
                )

        class _SrvBridge(QObject):
            done = Signal(str)

        srv_bridge = _SrvBridge()

        def _on_server_done(msg: str):
            btn_start_srv.setEnabled(True)
            _refresh_server_status()
            _refresh_status_views()
            QMessageBox.information(dlg, "GPT-SoVITS 서버", msg)

        srv_bridge.done.connect(_on_server_done)

        def _start_server_now():
            btn_start_srv.setEnabled(False)
            lbl_srv_status.setText("GPT-SoVITS 서버를 기동하는 중이에요… 최대 90초 걸릴 수 있어요.")
            st_fields = _server_settings_from_fields()
            override = {
                "auto_start": st_fields.server_auto_start,
                "install_dir": st_fields.server_install_dir,
                "python_exe": st_fields.server_python_exe,
                "yaml": st_fields.server_yaml,
            }

            def _worker():
                try:
                    st_srv = controller.start_server_now(override)
                    msg = st_srv.message
                except Exception as exc:
                    msg = f"서버 기동 실패: {exc}"
                srv_bridge.done.emit(msg)

            threading.Thread(target=_worker, daemon=True).start()

        btn_find_dir.clicked.connect(_auto_find_dir)
        btn_start_srv.clicked.connect(_start_server_now)
        voice_form.addRow("GPT-SoVITS 서버", lbl_srv_status)
        voice_form.addRow(lbl_srv_warn)
        voice_form.addRow(srv_btn_row)
        _refresh_server_status()
        tabs.addTab(voice_tab, "보이스 · GPT-SoVITS")

        # --- 탭 2: 하이브리드 LLM (Ollama / Gemini) ---
        llm_tab = QWidget()
        llm_form = QFormLayout(llm_tab)

        ed_ollama_host = QLineEdit(st.ollama_host or "http://127.0.0.1:11434")
        ed_ollama_model = QLineEdit(st.ollama_model or "qwen2.5:7b")
        cb_hybrid = QCheckBox("복합 요청 시 외부 API 자동 에스컬레이션 (hybrid.enabled)")
        cb_hybrid.setChecked(True if st.hybrid_enabled is None else bool(st.hybrid_enabled))
        cb_fb_en = QCheckBox("외부 API 폴백/에스컬레이션 사용 (fallback_api.enabled)")
        cb_fb_en.setChecked(True if st.fallback_api_enabled is None else bool(st.fallback_api_enabled))
        ed_fb_url = QLineEdit(
            st.fallback_api_base_url or "https://generativelanguage.googleapis.com/v1beta/openai"
        )
        ed_fb_model = QLineEdit(st.fallback_api_model or "gemini-2.5-flash")
        ed_fb_env = QLineEdit(st.fallback_api_key_env or "GEMINI_API_KEY")
        lbl_key_note = QLabel(
            "보안 안내: 실제 API 키 값은 여기 입력하지 말고 Windows 환경 변수(기본 GEMINI_API_KEY)에 설정하세요."
        )
        lbl_key_note.setWordWrap(True)
        lbl_key_note.setStyleSheet("color:#6B7280; font-size:11px;")

        llm_form.addRow("Ollama 엔드포인트", ed_ollama_host)
        llm_form.addRow("Ollama 모델", ed_ollama_model)
        llm_form.addRow(cb_hybrid)
        llm_form.addRow(cb_fb_en)
        llm_form.addRow("Gemini/외부 API URL", ed_fb_url)
        llm_form.addRow("Gemini/외부 API 모델", ed_fb_model)
        llm_form.addRow("API 키 환경 변수명", ed_fb_env)
        llm_form.addRow(lbl_key_note)
        tabs.addTab(llm_tab, "하이브리드 LLM")

        # --- 탭 3: 자동 업데이트 ---
        upd_tab = QWidget()
        upd_form = QFormLayout(upd_tab)

        cb_upd_en = QCheckBox("시작 시 자동 업데이트 확인")
        cb_upd_en.setChecked(st.updater_enabled)
        ed_upd_url = QLineEdit(st.updater_manifest_url)
        ed_upd_url.setPlaceholderText("https://api.github.com/repos/seabar18lom-alt/aki--Agent-/releases/latest")
        cb_upd_auto = QCheckBox("새 버전 발견 시 묻지 않고 자동 적용 (auto_apply)")
        cb_upd_auto.setChecked(st.updater_auto_apply)
        cb_progress = QCheckBox("작업 진행률 표시 (트레이 툴팁 · 미니 진행 카드 · 호출 팝업)")
        cb_progress.setChecked(True if st.progress_enabled is None else bool(st.progress_enabled))

        upd_form.addRow(cb_upd_en)
        upd_form.addRow("업데이트 URL", ed_upd_url)
        upd_form.addRow(cb_upd_auto)
        upd_form.addRow(cb_progress)
        tabs.addTab(upd_tab, "자동 업데이트")

        # --- 탭 4: 음성 호출 ('아키야') ---
        wake_tab = QWidget()
        wake_form = QFormLayout(wake_tab)

        cb_wake_en = QCheckBox('"아키야" 음성 호출 사용 (백그라운드 마이크 대기)')
        cb_wake_en.setChecked(bool(st.wake_word_enabled))
        ed_wake_phrases = QLineEdit(", ".join(st.wake_word_phrases or list(DEFAULT_WAKE_PHRASES)))
        ed_wake_phrases.setPlaceholderText("아키야, 아키아, 아기야, 악기야, 아키, aki")
        ed_wake_hide = QLineEdit(str(st.wake_word_auto_hide_sec if st.wake_word_auto_hide_sec is not None else 15))
        ed_wake_ack = QPlainTextEdit("\n".join(st.wake_word_ack_phrases or list(DEFAULT_ACK_PHRASES)))
        ed_wake_ack.setMaximumHeight(78)
        cmb_wake_stt = QComboBox()
        cmb_wake_stt.addItems(list(STT_BACKEND_CHOICES))
        cmb_wake_stt.setCurrentText(st.wake_word_stt_backend or "auto")

        # v0.7.1: 입력 장치 드롭다운(첫 항목 = 시스템 기본 사용) + 되돌림 장치 경고 배지
        devices_now = list_audio_input_devices()
        cmb_wake_device = QComboBox()
        cmb_wake_device.addItem(DEFAULT_INPUT_DEVICE_LABEL, "")
        selected_device = str(st.wake_word_input_device or "").strip()
        matched_index = 0
        for dev in devices_now:
            cmb_wake_device.addItem(format_device_display_label(dev), dev.name)
            if selected_device and dev.name.casefold() == selected_device.casefold():
                matched_index = cmb_wake_device.count() - 1
        if selected_device and matched_index == 0:
            # 설정에는 있으나 지금 연결되어 있지 않은 장치: 선택은 유지하고 폴백 안내를 보여 준다.
            cmb_wake_device.addItem(format_missing_device_label(selected_device), selected_device)
            matched_index = cmb_wake_device.count() - 1
        cmb_wake_device.setCurrentIndex(matched_index)

        lbl_wake_device_warn = QLabel("")
        lbl_wake_device_warn.setWordWrap(True)
        lbl_wake_device_warn.setStyleSheet(
            "background-color:#FEF3C7; color:#92400E; border:1px solid #F59E0B; "
            "border-radius:6px; padding:6px 8px; font-size:11px; font-weight:bold;"
        )
        lbl_wake_device_warn.setVisible(False)

        bar_wake_level = QProgressBar()
        bar_wake_level.setRange(0, 100)
        bar_wake_level.setValue(0)
        bar_wake_level.setFormat("%p%")
        bar_wake_level.setFixedHeight(20)
        bar_wake_level.setStyleSheet(
            "QProgressBar { border:1px solid #CBD5E1; border-radius:6px; text-align:center; "
            "background:#F1F5F9; color:#0F172A; font-size:11px; } "
            "QProgressBar::chunk { background-color:#0EA5E9; border-radius:5px; }"
        )
        lbl_wake_diag = QLabel("")
        lbl_wake_diag.setWordWrap(True)
        lbl_wake_diag.setMinimumHeight(92)
        lbl_wake_diag.setStyleSheet(
            "color:#374151; font-size:11px; background:#F9FAFB; border:1px solid #E5E7EB; "
            "border-radius:6px; padding:6px 8px;"
        )

        def _update_wake_device_warning():
            requested = str(cmb_wake_device.currentData() or "").strip()
            effective, fell_back = resolve_input_device_name(requested, devices_now)
            shown = effective or requested
            warn = loopback_device_warning(shown)
            if not warn and fell_back and requested:
                warn = f"'{requested}' 장치가 지금 연결되어 있지 않아 시스템 기본 장치로 열 예정이에요."
            if warn:
                lbl_wake_device_warn.setText(f"⚠ {warn}")
                lbl_wake_device_warn.setVisible(True)
            else:
                lbl_wake_device_warn.setText("")
                lbl_wake_device_warn.setVisible(False)
            tip_lines: list[str] = []
            if shown:
                tip_lines.append(f"지금 사용할 입력 장치: {shown}")
            if warn:
                tip_lines.append(f"⚠ {warn}")
            else:
                tip_lines.append("실제 '마이크'로 들어오는 장치를 고르세요. '시스템 기본 사용'은 Windows 기본 입력 장치를 씁니다.")
            cmb_wake_device.setToolTip("\n".join(tip_lines))

        cmb_wake_device.currentIndexChanged.connect(lambda _idx: _update_wake_device_warning())
        _update_wake_device_warning()

        lbl_wake_note = QLabel(
            "· 호출어는 쉼표로, 응답 멘트는 한 줄에 하나씩 입력하세요.\n"
            "· STT auto = SpeechRecognition(가벼운 온라인 한국어 인식) 우선 → faster-whisper(오프라인) 대체.\n"
            "· 아키가 말하는 동안에는 리스너를 자동으로 멈춰 자기 목소리 에코를 막습니다. × 버튼은 팝업만 숨깁니다.\n"
            "· 입력 레벨 막대가 말하는 동안 움직이면 내 목소리가 들어오고 있다는 뜻입니다. 입력 장치 변경은 저장 후 바로 적용돼요."
        )
        lbl_wake_note.setWordWrap(True)
        lbl_wake_note.setStyleSheet("color:#6B7280; font-size:11px;")

        wake_form.addRow(cb_wake_en)
        wake_form.addRow("입력 장치", cmb_wake_device)
        wake_form.addRow(lbl_wake_device_warn)
        wake_form.addRow("입력 레벨", bar_wake_level)
        wake_form.addRow("호출어 진단", lbl_wake_diag)
        wake_form.addRow("호출어 (쉼표 구분)", ed_wake_phrases)
        wake_form.addRow("자동 숨김 (초)", ed_wake_hide)
        wake_form.addRow("응답 멘트 (한 줄에 하나)", ed_wake_ack)
        wake_form.addRow("STT 백엔드", cmb_wake_stt)
        wake_form.addRow(lbl_wake_note)
        tabs.addTab(wake_tab, "음성 호출")

        wake_diag_timer = QTimer(dlg)
        wake_diag_timer.setInterval(150)

        def _refresh_wake_diag():
            listener = controller.wake_listener
            diag_fn = getattr(listener, "diagnostics", None)
            if not callable(diag_fn):
                bar_wake_level.setValue(0)
                lbl_wake_diag.setText(format_input_diagnostics(0, "", [], running=False))
                return
            try:
                diag = diag_fn()
            except Exception:
                return
            level = max(0, min(100, int(diag.get("level", 0) or 0)))
            bar_wake_level.setValue(level)
            active = str(diag.get("active_device") or "").strip()
            if not active:
                requested = str(cmb_wake_device.currentData() or "").strip()
                active, _fell = resolve_input_device_name(requested, devices_now)
                active = active or requested
            lbl_wake_diag.setText(
                format_input_diagnostics(
                    level,
                    active,
                    diag.get("recent") or [],
                    running=bool(diag.get("running")),
                    stt_name=str(diag.get("stt") or ""),
                )
            )

        wake_diag_timer.timeout.connect(_refresh_wake_diag)
        wake_diag_timer.start()
        dlg.finished.connect(lambda _result: wake_diag_timer.stop())
        _refresh_wake_diag()

        root_lay.addWidget(tabs, 1)

        btn_save = QPushButton("저장 및 적용")
        btn_cancel = QPushButton("취소")
        btns = QHBoxLayout()
        btns.addStretch(1)
        btns.addWidget(btn_save)
        btns.addWidget(btn_cancel)
        root_lay.addLayout(btns)

        def _do_save():
            try:
                t_raw = float(ed_temp.text().strip() or "1")
                t_val: float | int = int(t_raw) if t_raw.is_integer() else t_raw
            except ValueError:
                QMessageBox.warning(dlg, "입력 오류", "temperature는 숫자로 입력하세요.")
                return
            try:
                wake_hide_val = float(ed_wake_hide.text().strip() or "15")
                if wake_hide_val < 1:
                    raise ValueError
            except ValueError:
                QMessageBox.warning(dlg, "입력 오류", "자동 숨김 시간은 1 이상의 숫자(초)로 입력하세요.")
                return
            wake_phrases = [p.strip() for p in ed_wake_phrases.text().split(",") if p.strip()]
            wake_acks = [line.strip() for line in ed_wake_ack.toPlainText().splitlines() if line.strip()]
            new_st = TraySettings(
                voice_enabled=cb_voice.isChecked(),
                gpt_sovits_enabled=cb_gs.isChecked(),
                server_auto_start=cb_auto.isChecked(),
                server_install_dir=ed_dir.text().strip(),
                server_python_exe=ed_py.text().strip() or "runtime/python.exe",
                server_yaml=ed_yaml.text().strip() or "GPT_SoVITS/configs/tts_infer.yaml",
                sovits_weights_path=ed_pth.text().strip(),
                gpt_weights_path=ed_ckpt.text().strip(),
                ref_audio_path=ed_ref.text().strip() or "assets/18_ref_cut.wav",
                text_split_method=cmb_split.currentText(),
                temperature=t_val,
                auto_play=cb_play.isChecked(),
                updater_enabled=cb_upd_en.isChecked(),
                updater_manifest_url=ed_upd_url.text().strip(),
                updater_auto_apply=cb_upd_auto.isChecked(),
                progress_enabled=cb_progress.isChecked(),
                ollama_host=ed_ollama_host.text().strip() or "http://127.0.0.1:11434",
                ollama_model=ed_ollama_model.text().strip() or "qwen2.5:7b",
                hybrid_enabled=cb_hybrid.isChecked(),
                fallback_api_enabled=cb_fb_en.isChecked(),
                fallback_api_base_url=(
                    ed_fb_url.text().strip() or "https://generativelanguage.googleapis.com/v1beta/openai"
                ),
                fallback_api_model=ed_fb_model.text().strip() or "gemini-2.5-flash",
                fallback_api_key_env=ed_fb_env.text().strip() or "GEMINI_API_KEY",
                wake_word_enabled=cb_wake_en.isChecked(),
                wake_word_phrases=wake_phrases,
                wake_word_stt_backend=cmb_wake_stt.currentText(),
                wake_word_auto_hide_sec=wake_hide_val,
                wake_word_ack_phrases=wake_acks,
                wake_word_input_device=str(cmb_wake_device.currentData() or "").strip(),
            )
            saved = save_tray_settings(controller.base_dir, new_st)
            controller.reload_config()
            controller.progress.set_enabled(bool(new_st.progress_enabled))
            _, wmsg = controller.apply_settings_weights(new_st)
            act_wake_toggle.setChecked(bool(controller.wake_config.enabled))
            _start_wake_runtime(notify_missing=True)
            speak_cb.setChecked(bool(controller.cfg.voice.get("enabled", True)))
            _refresh_status_views()
            _refresh_server_status()
            QMessageBox.information(dlg, "저장 완료", f"설정을 저장하고 즉시 반영했습니다.\n{saved}\n\n가중치 적용: {wmsg}")
            dlg.accept()

        btn_save.clicked.connect(_do_save)
        btn_cancel.clicked.connect(dlg.reject)
        dlg.exec()

    # 환경 점검 창
    def _open_env_check():
        dlg = QDialog()
        dlg.setWindowTitle(f"환경 점검 (aki-agent v{controller.app_version})")
        dlg.resize(650, 460)
        lay = QVBoxLayout(dlg)
        out = QPlainTextEdit()
        out.setReadOnly(True)
        out.setPlainText(controller.run_env_check())
        lay.addWidget(out)
        btn = QPushButton("닫기")
        btn.clicked.connect(dlg.accept)
        lay.addWidget(btn)
        dlg.exec()

    def _voice_test():
        def _worker():
            try:
                msg = controller.test_voice()
            except Exception as exc:
                msg = f"목소리 테스트 실패: {exc}"
            bridge.notify.emit("aki-agent 목소리 테스트", msg)

        threading.Thread(target=_worker, daemon=True).start()

    bridge.notify.connect(lambda t, m: (_refresh_status_views(), tray.showMessage(t, m, icon, 5000)))
    bridge.server_ready.connect(
        lambda m: (_refresh_status_views(), tray.showMessage(f"aki-agent v{controller.app_version}", m, icon, 5000))
    )
    bridge.update_found.connect(_on_update_found)
    bridge.update_done.connect(_on_update_done)

    menu = QMenu()
    act_chat = QAction("대화 창 열기", menu)
    act_wake_toggle = QAction('🎙️ "아키야" 음성 호출', menu)
    act_wake_toggle.setCheckable(True)
    act_wake_toggle.setChecked(bool(controller.wake_config.enabled))
    act_wake_open = QAction("🪟 아키 팝업 열기", menu)
    act_wake_test = QAction('🔊 "아키야" 호출 테스트', menu)
    act_test = QAction("목소리 테스트", menu)
    act_env = QAction("환경 점검", menu)
    act_upd = QAction("업데이트 확인", menu)
    act_cfg = QAction("설정", menu)
    act_quit = QAction("종료", menu)

    def _on_toggle_wake(checked: bool):
        controller.set_wake_word_enabled(bool(checked))
        _start_wake_runtime(notify_missing=True)
        _refresh_status_views()

    act_chat.triggered.connect(lambda: (_refresh_status_views(), chat_dlg.show(), chat_dlg.raise_(), chat_dlg.activateWindow()))
    act_wake_toggle.triggered.connect(_on_toggle_wake)
    act_wake_open.triggered.connect(_wake_open_popup)
    act_wake_test.triggered.connect(_wake_call_test)
    act_test.triggered.connect(_voice_test)
    act_env.triggered.connect(_open_env_check)
    act_upd.triggered.connect(_manual_check_update)
    act_cfg.triggered.connect(_open_settings)
    act_quit.triggered.connect(_quit)

    menu.addAction(act_chat)
    menu.addSeparator()
    menu.addAction(act_wake_toggle)
    menu.addAction(act_wake_open)
    menu.addAction(act_wake_test)
    menu.addSeparator()
    menu.addAction(act_test)
    menu.addAction(act_env)
    menu.addAction(act_upd)
    menu.addAction(act_cfg)
    menu.addSeparator()
    menu.addAction(act_quit)

    tray.setContextMenu(menu)
    tray.activated.connect(
        lambda reason: (_refresh_status_views(), chat_dlg.show(), chat_dlg.raise_())
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick
        else None
    )
    tray.show()

    def _bg_startup():
        st = controller.startup()
        bridge.server_ready.emit(st.message)
        bridge.wake_startup.emit()
        last_err = controller.pop_update_last_error()
        if last_err:
            bridge.notify.emit("aki-agent 업데이트 안내", f"지난 업데이트 적용에 문제가 있었어요: {last_err}")
        if launched_by_launcher():
            # v0.7.2: 부트스트랩 런처가 앱을 띄우기 전에 이미 업데이트를 확인·적용했으므로 중복 확인을 건너뛴다.
            return
        upd = controller.check_update_safe()
        if upd and upd.has_update:
            bridge.update_found.emit(upd)

    threading.Thread(target=_bg_startup, daemon=True).start()
    return app.exec()
