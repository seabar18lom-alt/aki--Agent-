"""설정 로드 및 경로 검증 모듈."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_EXPECTED_CHANNEL_ID = "UC0ddYeG_lC9uwZ_mRhClB-g"
DEFAULT_SIZE = "가로 FHD · 1920×1080"
DEFAULT_SCOPES = (
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
)


class ConfigError(ValueError):
    """설정 누락 또는 검증 실패 예외."""


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], val)
        else:
            merged[key] = val
    return merged


def resolve_path(raw: str | Path, base_dir: Path) -> Path:
    path = Path(os.path.expanduser(str(raw)))
    if path.is_absolute():
        return path.resolve()
    return (base_dir / path).resolve()


@dataclass(slots=True)
class AgentConfig:
    base_dir: Path
    raw: dict[str, Any]
    persona: dict[str, Any] = field(default_factory=dict)
    migrations: list[str] = field(default_factory=list)

    @property
    def agent_name(self) -> str:
        return str(self.raw.get("agent_name", "aki-agent"))

    @property
    def version(self) -> str:
        from aki_agent import __version__

        return str(self.raw.get("version", __version__))

    @property
    def paths(self) -> dict[str, Any]:
        return self.raw.get("paths", {})

    @property
    def brain(self) -> dict[str, Any]:
        return self.raw.get("brain", {})

    @property
    def voice(self) -> dict[str, Any]:
        return self.raw.get("voice", {})

    @property
    def video(self) -> dict[str, Any]:
        return self.raw.get("video", {})

    @property
    def automation(self) -> dict[str, Any]:
        return self.raw.get("automation", {})

    @property
    def updater(self) -> dict[str, Any]:
        return self.raw.get("updater", {})

    @property
    def youtube(self) -> dict[str, Any]:
        return self.raw.get("youtube", {})

    @property
    def file_access(self) -> dict[str, Any]:
        return self.raw.get("file_access", {})

    @property
    def cmd_access(self) -> dict[str, Any]:
        return self.raw.get("cmd_access", {})

    @property
    def remote_jobs(self) -> dict[str, Any]:
        return self.raw.get("remote_jobs", {})

    @property
    def remote_api(self) -> dict[str, Any]:
        return self.raw.get("remote_api", {})

    @property
    def agent_loop(self) -> dict[str, Any]:
        return self.raw.get("agent_loop", {})

    @property
    def comfyui(self) -> dict[str, Any]:
        return self.raw.get("comfyui", {})

    @property
    def tools(self) -> dict[str, Any]:
        """v1.3.0: 도구 레지스트리 설정(예: disabled 목록). 없으면 빈 dict."""
        val = self.raw.get("tools", {})
        return val if isinstance(val, dict) else {}

    @property
    def voice_id(self) -> dict[str, Any]:
        """v1.4.0: Voice ID(내 목소리 본인인증) 설정. 없으면 빈 dict(기본 꺼짐)."""
        val = self.raw.get("voice_id", {})
        return val if isinstance(val, dict) else {}

    @property
    def memory(self) -> dict[str, Any]:
        """v1.7.0: 장기 기억 저장소(SQLite) 설정. 없으면 빈 dict(기본 켜짐)."""
        val = self.raw.get("memory", {})
        return val if isinstance(val, dict) else {}

    @property
    def reminders(self) -> dict[str, Any]:
        """v1.7.0: 리마인더·스케줄러 설정. 없으면 빈 dict(기본 켜짐)."""
        val = self.raw.get("reminders", {})
        return val if isinstance(val, dict) else {}

    @property
    def hud(self) -> dict[str, Any]:
        """v1.11.0: 시계 위 투명 미니 위젯·최상단 오버레이 설정. 없으면 빈 dict(기본값 병합)."""
        val = self.raw.get("hud", {})
        return val if isinstance(val, dict) else {}

    @property
    def discord_proxy(self) -> dict[str, Any]:
        """v1.13.0: 디코 대리 모드 설정(오디오 입출력만·기본 OFF). 없으면 빈 dict."""
        val = self.raw.get("discord_proxy", {})
        return val if isinstance(val, dict) else {}

    @property
    def vision(self) -> dict[str, Any]:
        """v1.18.0: 화면 보기(비전) 도구 `screen.look` 설정. 없으면 빈 dict(기본 켜짐)."""
        val = self.raw.get("vision", {})
        return val if isinstance(val, dict) else {}

    @property
    def persona_tone(self) -> str:
        """v1.13.0: 대화 분위기 프리셋(default / friendly / night)."""
        val = str(self.raw.get("persona_tone", "default") or "default").strip().lower()
        return val if val in ("default", "friendly", "night") else "default"

    def path(self, key: str, default: str) -> Path:
        return resolve_path(self.paths.get(key, default), self.base_dir)

    @property
    def memory_dir(self) -> Path:
        return self.path("memory_dir", "memory")

    @property
    def watch_dir(self) -> Path:
        return self.path("watch_dir", "inputs/songs")

    @property
    def audio_output_dir(self) -> Path:
        return self.path("audio_output_dir", "outputs/audio")

    @property
    def video_output_dir(self) -> Path:
        return self.path("video_output_dir", "outputs/video")

    @property
    def ledger_file(self) -> Path:
        return self.path("ledger_file", "outputs/ledger/upload_ledger.json")

    @property
    def processed_sources_file(self) -> Path:
        return self.path("processed_sources_file", "outputs/ledger/processed_sources.json")

    @property
    def pending_actions_file(self) -> Path:
        return self.path("pending_actions_file", "pending_actions.json")

    @property
    def api_usage_file(self) -> Path:
        return self.path("api_usage_file", "api_usage.json")

    @property
    def video_repo_path(self) -> Path:
        return resolve_path(self.video.get("repo_path", "../audio-video-program-"), self.base_dir)

    @property
    def client_secrets_file(self) -> Path:
        return resolve_path(self.youtube.get("client_secrets_file", "client_secrets.json"), self.base_dir)

    @property
    def token_file(self) -> Path:
        return resolve_path(self.youtube.get("token_file", "token.json"), self.base_dir)

    def ensure_runtime_dirs(self) -> None:
        for folder in (
            self.memory_dir,
            self.watch_dir,
            self.audio_output_dir,
            self.video_output_dir,
            self.ledger_file.parent,
            self.processed_sources_file.parent,
            self.pending_actions_file.parent,
        ):
            folder.mkdir(parents=True, exist_ok=True)


def validate_config(cfg: AgentConfig) -> list[str]:
    """필수 안전 규칙 및 설정 값 검증. 오류가 있으면 ConfigError를 발생시킨다."""
    errors: list[str] = []
    warnings: list[str] = []

    yt = cfg.youtube
    channel_id = str(yt.get("expected_channel_id", "")).strip()
    if not channel_id:
        errors.append("youtube.expected_channel_id가 비어 있습니다.")

    privacy = str(yt.get("default_privacy_status", "private")).strip().lower()
    if privacy not in ("private", "unlisted", "public"):
        errors.append(f"유효하지 않은 youtube.default_privacy_status: {privacy}")
    elif privacy != "private":
        warnings.append(f"보안 권장: 기본 업로드 공개 상태가 '{privacy}'입니다. 'private' 유지를 권장합니다.")

    if bool(yt.get("default_made_for_kids", False)):
        errors.append("안전 정책 위반: youtube.default_made_for_kids는 false여야 합니다.")

    if not bool(yt.get("require_approval", True)):
        errors.append("안전 정책 위반: youtube.require_approval은 true여야 합니다.")

    fb = cfg.brain.get("fallback_api", {})
    limit = fb.get("daily_cost_limit_usd", 0.5)
    try:
        limit_val = float(limit)
        if limit_val < 0:
            errors.append("brain.fallback_api.daily_cost_limit_usd는 0 이상이어야 합니다.")
    except (TypeError, ValueError):
        errors.append("brain.fallback_api.daily_cost_limit_usd는 숫자여야 합니다.")

    hybrid = cfg.brain.get("hybrid", {})
    if isinstance(hybrid, dict):
        for key in ("min_chars", "keyword_min_chars", "multi_step_min_lines", "multi_question_min_count"):
            if key in hybrid:
                try:
                    if int(hybrid[key]) < 0:
                        errors.append(f"brain.hybrid.{key}는 0 이상의 정수여야 합니다.")
                except (TypeError, ValueError):
                    errors.append(f"brain.hybrid.{key}는 정수여야 합니다.")
        if "keywords" in hybrid and not isinstance(hybrid["keywords"], list):
            errors.append("brain.hybrid.keywords는 문자열 배열이어야 합니다.")

    # v1.6.0: 간결 답변 모드 + tool-call 루프 설정 검증
    if "concise_mode" in cfg.brain and not isinstance(cfg.brain.get("concise_mode"), bool):
        errors.append("brain.concise_mode는 true/false여야 합니다.")
    tool_loop = cfg.brain.get("tool_loop")
    if isinstance(tool_loop, dict):
        if "enabled" in tool_loop and not isinstance(tool_loop.get("enabled"), bool):
            errors.append("brain.tool_loop.enabled는 true/false여야 합니다.")
        if "max_tool_rounds" in tool_loop:
            raw_rounds = tool_loop.get("max_tool_rounds")
            try:
                if isinstance(raw_rounds, bool):
                    raise ValueError
                if int(raw_rounds) < 1:
                    errors.append("brain.tool_loop.max_tool_rounds는 1 이상의 정수여야 합니다.")
            except (TypeError, ValueError):
                errors.append("brain.tool_loop.max_tool_rounds는 1 이상의 정수여야 합니다.")

    # v1.7.0: 장기 기억·리마인더 설정 검증
    mem_cfg = cfg.raw.get("memory")
    if isinstance(mem_cfg, dict):
        if "enabled" in mem_cfg and not isinstance(mem_cfg.get("enabled"), bool):
            errors.append("memory.enabled는 true/false여야 합니다.")
        for key in ("max_entries", "max_content_chars", "context_limit"):
            if key in mem_cfg:
                raw_val = mem_cfg.get(key)
                try:
                    if isinstance(raw_val, bool):
                        raise ValueError
                    if int(raw_val) < 1:
                        errors.append(f"memory.{key}는 1 이상의 정수여야 합니다.")
                except (TypeError, ValueError):
                    errors.append(f"memory.{key}는 1 이상의 정수여야 합니다.")
    rem_cfg = cfg.raw.get("reminders")
    if isinstance(rem_cfg, dict):
        if "enabled" in rem_cfg and not isinstance(rem_cfg.get("enabled"), bool):
            errors.append("reminders.enabled는 true/false여야 합니다.")
        if "speak" in rem_cfg and not isinstance(rem_cfg.get("speak"), bool):
            errors.append("reminders.speak는 true/false여야 합니다.")
        if "poll_interval_sec" in rem_cfg:
            raw_poll = rem_cfg.get("poll_interval_sec")
            try:
                if isinstance(raw_poll, bool):
                    raise ValueError
                if not (0.05 <= float(raw_poll) <= 3600.0):
                    errors.append("reminders.poll_interval_sec는 0.05~3600 사이 숫자여야 합니다.")
            except (TypeError, ValueError):
                errors.append("reminders.poll_interval_sec는 숫자여야 합니다.")
        if "max_pending" in rem_cfg:
            raw_mp = rem_cfg.get("max_pending")
            try:
                if isinstance(raw_mp, bool) or int(raw_mp) < 1:
                    errors.append("reminders.max_pending은 1 이상의 정수여야 합니다.")
            except (TypeError, ValueError):
                errors.append("reminders.max_pending은 1 이상의 정수여야 합니다.")
    # v1.8.0: 파일 검색·읽기 + 안전한 셸 도구 설정 검증
    tools_cfg = cfg.raw.get("tools")
    if isinstance(tools_cfg, dict):
        if "shell_enabled" in tools_cfg and not isinstance(tools_cfg.get("shell_enabled"), bool):
            errors.append("tools.shell_enabled는 true/false여야 합니다.")
        if "shell_timeout_sec" in tools_cfg:
            raw_t = tools_cfg.get("shell_timeout_sec")
            try:
                if isinstance(raw_t, bool):
                    raise ValueError
                t_val = float(raw_t)
                if not (1.0 <= t_val <= 60.0):
                    errors.append("tools.shell_timeout_sec는 1~60 사이 숫자여야 합니다.")
            except (TypeError, ValueError):
                errors.append("tools.shell_timeout_sec는 숫자여야 합니다.")
        if "file_roots" in tools_cfg:
            roots_t = tools_cfg.get("file_roots")
            if isinstance(roots_t, str):
                roots_t = [roots_t]
            if not isinstance(roots_t, list) or any(not str(r or "").strip() for r in roots_t):
                errors.append("tools.file_roots는 비어 있지 않은 문자열 배열이어야 합니다.")
        # v1.9.0: Playwright 브라우저 도구(browser.*) 설정 검증
        if "browser_enabled" in tools_cfg and not isinstance(tools_cfg.get("browser_enabled"), bool):
            errors.append("tools.browser_enabled는 true/false여야 합니다.")
        if "browser_headless" in tools_cfg and not isinstance(tools_cfg.get("browser_headless"), bool):
            errors.append("tools.browser_headless는 true/false여야 합니다.")
        if "browser_timeout_sec" in tools_cfg:
            raw_bt = tools_cfg.get("browser_timeout_sec")
            try:
                if isinstance(raw_bt, bool):
                    raise ValueError
                bt_val = float(raw_bt)
                if not (1.0 <= bt_val <= 120.0):
                    errors.append("tools.browser_timeout_sec는 1~120 사이 숫자여야 합니다.")
            except (TypeError, ValueError):
                errors.append("tools.browser_timeout_sec는 숫자여야 합니다.")
        # v1.12.0: Obscura 초경량 브라우저 백엔드 선택·경로 검증
        if "browser_backend" in tools_cfg:
            raw_bb = tools_cfg.get("browser_backend")
            if not isinstance(raw_bb, str) or raw_bb.strip().lower() not in (
                "auto",
                "obscura",
                "playwright",
                "stdlib",
            ):
                errors.append(
                    "tools.browser_backend는 auto/obscura/playwright/stdlib 중 하나여야 합니다."
                )
        if "obscura_path" in tools_cfg and not isinstance(tools_cfg.get("obscura_path"), str):
            errors.append("tools.obscura_path는 문자열이어야 합니다.")

    # v1.11.0: 시계 위 미니 위젯·최상단 오버레이 설정 검증
    hud_cfg = cfg.raw.get("hud")
    if isinstance(hud_cfg, dict):
        for key in ("mini_widget_enabled", "always_on_top", "click_through"):
            if key in hud_cfg and not isinstance(hud_cfg.get(key), bool):
                errors.append(f"hud.{key}는 true/false여야 합니다.")
        if "topmost_refresh_ms" in hud_cfg:
            raw_ms = hud_cfg.get("topmost_refresh_ms")
            try:
                if isinstance(raw_ms, bool):
                    raise ValueError
                ms_val = float(raw_ms)
                if not (100.0 <= ms_val <= 10000.0):
                    errors.append("hud.topmost_refresh_ms는 100~10000 사이 숫자여야 합니다.")
            except (TypeError, ValueError):
                errors.append("hud.topmost_refresh_ms는 숫자여야 합니다.")
        for key in ("widget_x", "widget_y"):
            raw_pos = hud_cfg.get(key)
            if raw_pos is None:
                continue
            try:
                if isinstance(raw_pos, bool) or not isinstance(raw_pos, int):
                    raise ValueError
            except (TypeError, ValueError):
                errors.append(f"hud.{key}는 정수 또는 null이어야 합니다.")
        # v1.11.1: 미니 위젯 초상 교체 경로(선택, 기본 ""=번들 공식 아키)
        if "avatar_path" in hud_cfg and not isinstance(hud_cfg.get("avatar_path"), str):
            errors.append("hud.avatar_path는 문자열이어야 합니다.")
        # v1.12.1: 미니 위젯 위치 규칙 버전(0/1=v1.11.x 레거시, 2=화면 위 가운데 기본)
        if "position_version" in hud_cfg:
            raw_pv = hud_cfg.get("position_version")
            if isinstance(raw_pv, bool) or not isinstance(raw_pv, int) or raw_pv < 0:
                errors.append("hud.position_version은 0 이상의 정수여야 합니다.")
        # v1.14.0: Agent Factory가 고른 위젯 기본 위치·HUD 테마
        if "widget_anchor" in hud_cfg:
            raw_anchor = hud_cfg.get("widget_anchor")
            if not isinstance(raw_anchor, str) or raw_anchor.strip().lower() not in ("top_center", "bottom_right"):
                errors.append("hud.widget_anchor는 top_center/bottom_right 중 하나여야 합니다.")
        if "theme" in hud_cfg:
            raw_theme = hud_cfg.get("theme")
            if not isinstance(raw_theme, str) or raw_theme.strip().lower() not in (
                "najeon_dark",
                "midnight_cyan",
                "warm_hanji",
            ):
                errors.append("hud.theme는 najeon_dark/midnight_cyan/warm_hanji 중 하나여야 합니다.")

    # v1.13.0: 대화 분위기 프리셋(persona_tone) + 디코 대리 모드(discord_proxy.*) 설정 검증
    if "persona_tone" in cfg.raw:
        raw_tone = cfg.raw.get("persona_tone")
        if not isinstance(raw_tone, str) or raw_tone.strip().lower() not in ("default", "friendly", "night"):
            errors.append("persona_tone은 default/friendly/night 중 하나여야 합니다.")
    dp_cfg = cfg.raw.get("discord_proxy")
    if isinstance(dp_cfg, dict) and dp_cfg:
        if "enabled" in dp_cfg and not isinstance(dp_cfg.get("enabled"), bool):
            errors.append("discord_proxy.enabled는 true/false여야 합니다.")
        for key, max_chars in (("wake_word", 40), ("llm_model", 120), ("tts_profile", 40)):
            if key in dp_cfg:
                val = dp_cfg.get(key)
                if not isinstance(val, str) or not val.strip():
                    errors.append(f"discord_proxy.{key}는 비어 있지 않은 문자열이어야 합니다.")
                elif len(val) > max_chars:
                    errors.append(f"discord_proxy.{key}는 {max_chars}자 이하여야 합니다.")
        if "stt_backend" in dp_cfg:
            raw_sb = dp_cfg.get("stt_backend")
            if not isinstance(raw_sb, str) or raw_sb.strip().lower().replace("-", "_") not in (
                "auto",
                "speech_recognition",
                "faster_whisper",
            ):
                errors.append("discord_proxy.stt_backend는 auto/speech_recognition/faster_whisper 중 하나여야 합니다.")
        for key in ("listen_device", "speak_device"):
            if key in dp_cfg and not isinstance(dp_cfg.get(key), str):
                errors.append(f"discord_proxy.{key}는 문자열이어야 합니다.")
        if "sample_rate" in dp_cfg:
            raw_sr = dp_cfg.get("sample_rate")
            try:
                if isinstance(raw_sr, bool) or not isinstance(raw_sr, int):
                    raise ValueError
                if not (8000 <= int(raw_sr) <= 48000):
                    errors.append("discord_proxy.sample_rate는 8000~48000 사이 정수여야 합니다.")
            except (TypeError, ValueError):
                errors.append("discord_proxy.sample_rate는 8000~48000 사이 정수여야 합니다.")

    # v1.18.0: 화면 보기(비전) 도구(screen.look) 설정 검증
    vision_cfg = cfg.raw.get("vision")
    if vision_cfg is not None:
        if not isinstance(vision_cfg, dict):
            errors.append("vision 섹션은 객체(dict)여야 합니다.")
        else:
            if "enabled" in vision_cfg and not isinstance(vision_cfg.get("enabled"), bool):
                errors.append("vision.enabled는 true/false여야 합니다.")
            if "model" in vision_cfg:
                model_val = vision_cfg.get("model")
                if not isinstance(model_val, str) or not model_val.strip():
                    errors.append("vision.model은 비어 있지 않은 문자열이어야 합니다.")
                elif len(model_val) > 120:
                    errors.append("vision.model은 120자 이하여야 합니다.")
            for key, lo, hi in (
                ("max_image_bytes", 50_000, 8_000_000),
                ("max_width", 320, 4096),
                ("max_height", 240, 4096),
                ("timeout_sec", 5, 180),
                ("max_output_tokens", 64, 4096),
                ("monitor", 1, 16),
            ):
                if key in vision_cfg:
                    raw_num = vision_cfg.get(key)
                    try:
                        if isinstance(raw_num, bool):
                            raise ValueError
                        num_val = int(raw_num)
                        if not (lo <= num_val <= hi):
                            errors.append(f"vision.{key}는 {lo}~{hi} 사이 정수여야 합니다.")
                    except (TypeError, ValueError):
                        errors.append(f"vision.{key}는 {lo}~{hi} 사이 정수여야 합니다.")
            if "temperature" in vision_cfg:
                raw_temp = vision_cfg.get("temperature")
                try:
                    if isinstance(raw_temp, bool):
                        raise ValueError
                    temp_val = float(raw_temp)
                    if not (0.0 <= temp_val <= 1.0):
                        errors.append("vision.temperature는 0~1 사이 숫자여야 합니다.")
                except (TypeError, ValueError):
                    errors.append("vision.temperature는 0~1 사이 숫자여야 합니다.")

    file_cfg = cfg.raw.get("file_access", {})
    if isinstance(file_cfg, dict) and bool(file_cfg.get("enabled", True)):
        roots = file_cfg.get("allowed_roots", ["workspace"])
        if isinstance(roots, str):
            roots = [roots]
        if not isinstance(roots, list) or not roots:
            errors.append("file_access.allowed_roots는 비어 있지 않은 문자열 배열이어야 합니다.")
        else:
            for root in roots:
                s = str(root or "").strip()
                if not s:
                    errors.append("file_access.allowed_roots에 빈 경로가 있습니다.")
                    continue
                normalized = s.replace("/", "\\").strip("\\").lower()
                if normalized in ("", ".") or (
                    len(normalized) == 2 and normalized[1] == ":" and normalized[0].isalpha()
                ):
                    errors.append(
                        f"file_access.allowed_roots에 드라이브/파일시스템 루트 전체는 지정할 수 없습니다: {root}"
                    )

    remote_api = cfg.raw.get("remote_api", {})
    if isinstance(remote_api, dict) and remote_api:
        from aki_agent.remote_api import RemoteAPIError, validate_bind_host

        try:
            validate_bind_host(
                str(remote_api.get("host", "127.0.0.1") or "127.0.0.1"),
                allow_tailscale=bool(remote_api.get("allow_tailscale", True)),
                allow_lan=bool(remote_api.get("allow_lan", False)),
            )
        except RemoteAPIError as exc:
            errors.append(str(exc))
        if "port" in remote_api:
            try:
                p_val = int(remote_api["port"])
                if not (0 <= p_val <= 65535):
                    errors.append("remote_api.port는 0~65535 사이 정수여야 합니다.")
            except (TypeError, ValueError):
                errors.append("remote_api.port는 정수여야 합니다.")

    if cfg.persona and not cfg.persona.get("confirmed_only", True):
        warnings.append("persona 설정에 confirmed_only=false가 감지되었습니다. 미확정 제안이 섞이지 않도록 확인하세요.")

    if not cfg.video_repo_path.exists():
        warnings.append(f"audio-video-program- 경로가 아직 존재하지 않습니다: {cfg.video_repo_path}")

    if errors:
        raise ConfigError("; ".join(errors))
    return warnings


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"JSON 파싱 실패 ({path}): {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"JSON 최상위 구조가 객체(dict)여야 합니다: {path}")
    return data


# v0.2.1 예시 설정의 기본값 — v0.2.x 사용자 agent.json을 덮어쓰기만 해도 v0.3 기능이 켜지도록
# "예전 기본값 그대로"인 항목만 v0.3 기본값으로 자동 이전한다(사용자가 직접 바꾼 값은 유지).
_LEGACY_V021_DEFAULTS: dict[tuple[str, ...], Any] = {
    ("brain", "ollama_model"): "qwen2.5:7b-instruct",
    ("brain", "fallback_api", "enabled"): False,
    ("brain", "fallback_api", "provider"): "openai_compatible",
    ("brain", "fallback_api", "base_url"): "https://api.openai.com/v1",
    ("brain", "fallback_api", "model"): "gpt-4o-mini",
    ("brain", "fallback_api", "api_key_env"): "AKI_FALLBACK_API_KEY",
    ("brain", "fallback_api", "estimated_cost_per_1k_input_usd"): 0.00015,
    ("brain", "fallback_api", "estimated_cost_per_1k_output_usd"): 0.0006,
    ("voice", "provider"): "edge_tts",
}


def _parse_version(raw: Any) -> tuple[int, ...]:
    nums: list[int] = []
    for part in str(raw or "0").split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        nums.append(int(digits) if digits else 0)
    return tuple(nums) or (0,)


def _get_nested(data: dict[str, Any], path: tuple[str, ...]) -> Any:
    cur: Any = data
    for key in path:
        if not isinstance(cur, dict) or key not in cur:
            return None
        cur = cur[key]
    return cur


def _set_nested(data: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    cur = data
    for key in path[:-1]:
        nxt = cur.get(key)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[key] = nxt
        cur = nxt
    cur[path[-1]] = value


_LEGACY_V030_DEFAULTS: dict[tuple[str, ...], Any] = {
    ("voice", "gpt_sovits", "text_split_method"): "cut5",
    ("voice", "gpt_sovits", "prompt_text"): "안녕하세요 오늘도 좋은 아침이에요 지금 시각은 아침 여덟 시 십 분입니다",
    ("voice", "gpt_sovits", "extra_params"): {},
}


def _apply_v04_migrations(
    merged: dict[str, Any],
    user_data: dict[str, Any],
    example_data: dict[str, Any],
) -> list[str]:
    """v0.3.x 기본값 그대로인 확정 변경 항목(cut5->cut1, prompt_text, temperature=1)만 v0.4로 안전 이전한다."""
    if _parse_version(user_data.get("version", "0.0.0")) >= (0, 4, 0):
        return []
    migrated: list[str] = []
    for path, old_default in _LEGACY_V030_DEFAULTS.items():
        if _get_nested(user_data, path) != old_default:
            continue
        new_default = _get_nested(example_data, path)
        if new_default is None or new_default == old_default:
            continue
        _set_nested(merged, path, new_default)
        migrated.append(".".join(path))
    return migrated


def _apply_v03_migrations(
    merged: dict[str, Any],
    user_data: dict[str, Any],
    example_data: dict[str, Any],
) -> list[str]:
    """v0.2.x 사용자 설정을 v0.3 기본값으로 안전하게 이전한다. 이전한 항목 경로 목록을 반환."""
    if _parse_version(user_data.get("version", "0.0.0")) >= (0, 3, 0):
        return []
    migrated: list[str] = []
    for path, old_default in _LEGACY_V021_DEFAULTS.items():
        if _get_nested(user_data, path) != old_default:
            continue
        new_default = _get_nested(example_data, path)
        if new_default is None or new_default == old_default:
            continue
        _set_nested(merged, path, new_default)
        migrated.append(".".join(path))
    return migrated


def _migrate_v1154_rounds_on_save(data: dict[str, Any], example_data: dict[str, Any]) -> None:
    """저장 직전, 예전 기본값 `4` 그대로인 max_tool_rounds를 12로 함께 이전한다.

    다른 설정 저장(예: remote.enable·HUD 설정)이 version을 1.15.4로 먼저 올려 버리면 다음 로드에서
    `_apply_v1154_migrations`가 건너뛰어질 수 있으므로 저장 시점에 같은 규칙으로 함께 이전한다.
    """
    if _parse_version(data.get("version", "0.0.0")) >= (1, 15, 4):
        return
    path = ("brain", "tool_loop", "max_tool_rounds")
    if _get_nested(data, path) != 4:
        return
    new_default = _get_nested(example_data, path)
    if new_default is None or new_default == 4:
        return
    _set_nested(data, path, new_default)


def _apply_v1154_migrations(
    merged: dict[str, Any],
    user_data: dict[str, Any],
    example_data: dict[str, Any],
) -> list[str]:
    """v1.15.4: 예전 기본값(4) 그대로인 brain.tool_loop.max_tool_rounds만 새 기본값 12로 이전한다.

    사용자가 직접 바꾼 다른 값은 건드리지 않고, v1.15.4 이상 설정의 명시값도 그대로 둔다.
    """
    if _parse_version(user_data.get("version", "0.0.0")) >= (1, 15, 4):
        return []
    path = ("brain", "tool_loop", "max_tool_rounds")
    if _get_nested(user_data, path) != 4:
        return []
    new_default = _get_nested(example_data, path)
    if new_default is None or new_default == 4:
        return []
    _set_nested(merged, path, new_default)
    return [".".join(path)]


def _expand_legacy_allowed_roots(data: dict[str, Any]) -> bool:
    """v1.16.0: 구버전 기본값 `["workspace"]` 하나만 있는 allowed_roots에 사용자 홈을 함께 추가한다."""
    file_access = data.get("file_access")
    if not isinstance(file_access, dict):
        return False
    roots = file_access.get("allowed_roots")
    if not (isinstance(roots, list) and [str(r).strip() for r in roots] == ["workspace"]):
        return False
    try:
        home = str(Path.home())
    except Exception:  # noqa: BLE001
        return False
    if not home or home in roots:
        return False
    file_access["allowed_roots"] = ["workspace", home]
    return True


def _migrate_v1160_roots_on_save(data: dict[str, Any]) -> None:
    """저장 직전, 구버전 기본값 allowed_roots=["workspace"]를 ["workspace", 홈]으로 함께 이전한다."""
    if _parse_version(data.get("version", "0.0.0")) >= (1, 16, 0):
        return
    _expand_legacy_allowed_roots(data)


def _apply_v1160_migrations(
    merged: dict[str, Any],
    user_data: dict[str, Any],
    example_data: dict[str, Any],
) -> list[str]:
    """v1.16.0: `file_access.allowed_roots`가 구버전 기본값 ["workspace"]뿐이면 사용자 홈을 함께 허용한다.

    `list_directory`가 Desktop·Downloads·Documents 같은 실제 홈 폴더 목록을 볼 수 있도록 하는 이동이며,
    민감 파일·폴더 숨김/차단 규칙은 그대로 유지한다. 사용자가 직접 추가한 루트는 건드리지 않는다.
    """
    if _parse_version(user_data.get("version", "0.0.0")) >= (1, 16, 0):
        return []
    roots_user = _get_nested(user_data, ("file_access", "allowed_roots"))
    if not (isinstance(roots_user, list) and [str(r).strip() for r in roots_user] == ["workspace"]):
        return []
    if _expand_legacy_allowed_roots(merged):
        return ["file_access.allowed_roots"]
    return []


def _migrate_v1180_models(data: dict[str, Any], example_data: dict[str, Any]) -> None:
    """v1.18.0: 예전 Gemini 기본 모델(gemini-2.5-flash)이 남아 있으면 gemini-3.5-flash-lite로 이전한다.

    `gemini-2.5-flash`는 Google API가 신규 사용자에게 HTTP 404로 종료(더 이상 사용 불가)하므로,
    구버전 기본값 그대로인 값만 새 기본값으로 바꾸고 사용자가 직접 고른 다른 모델은 보존한다.
    """
    legacy = "gemini-2.5-flash"
    new_fb_model = _get_nested(example_data, ("brain", "fallback_api", "model")) or "gemini-3.5-flash-lite"
    if _get_nested(data, ("brain", "fallback_api", "model")) == legacy:
        _set_nested(data, ("brain", "fallback_api", "model"), new_fb_model)
    new_vision_model = _get_nested(example_data, ("vision", "model")) or new_fb_model
    vision = data.get("vision")
    if isinstance(vision, dict) and vision.get("model") == legacy:
        vision["model"] = new_vision_model


def _migrate_v1180_models_on_save(data: dict[str, Any], example_data: dict[str, Any]) -> None:
    """저장 직전, 예전 Gemini 기본 모델 그대로인 값을 새 기본 모델로 함께 이전한다(다른 설정 저장 시 버전이 먼저 올라가는 문제 방지)."""
    if _parse_version(data.get("version", "0.0.0")) >= (1, 18, 0):
        return
    _migrate_v1180_models(data, example_data)


def _apply_v1180_migrations(
    merged: dict[str, Any],
    user_data: dict[str, Any],
    example_data: dict[str, Any],
) -> list[str]:
    """v1.18.0: brain.fallback_api.model·vision.model이 구버전 기본값 gemini-2.5-flash면 gemini-3.5-flash-lite로 이전."""
    if _parse_version(user_data.get("version", "0.0.0")) >= (1, 18, 0):
        return []
    before_fb = _get_nested(merged, ("brain", "fallback_api", "model"))
    vision_merged = merged.get("vision")
    before_vision = vision_merged.get("model") if isinstance(vision_merged, dict) else None
    _migrate_v1180_models(merged, example_data)
    migrated: list[str] = []
    if before_fb != _get_nested(merged, ("brain", "fallback_api", "model")):
        migrated.append("brain.fallback_api.model")
    after_vision = _get_nested(merged, ("vision", "model"))
    if before_vision != after_vision and isinstance(vision_merged, dict):
        migrated.append("vision.model")
    return migrated


def load_config(
    base_dir: str | Path | None = None,
    config_path: str | Path | None = None,
    persona_path: str | Path | None = None,
    ensure_dirs: bool = False,
) -> AgentConfig:
    """config/agent.json (없으면 agent.example.json)과 persona 설정을 로드·검증한다."""
    root = Path(base_dir).resolve() if base_dir else Path(__file__).resolve().parent.parent

    example_path = root / "config" / "agent.example.json"
    base_data: dict[str, Any] = _read_json(example_path) if example_path.exists() else {}

    chosen_cfg: Path | None
    if config_path is not None:
        chosen_cfg = resolve_path(config_path, root)
        if not chosen_cfg.exists():
            raise ConfigError(f"지정한 설정 파일을 찾을 수 없습니다: {chosen_cfg}")
    else:
        local_cfg = root / "config" / "agent.json"
        chosen_cfg = local_cfg if local_cfg.exists() else None

    if chosen_cfg is not None:
        user_data = _read_json(chosen_cfg)
        merged = _deep_merge(base_data, user_data)
        migrations = (
            _apply_v03_migrations(merged, user_data, base_data)
            + _apply_v04_migrations(merged, user_data, base_data)
            + _apply_v1154_migrations(merged, user_data, base_data)
            + _apply_v1160_migrations(merged, user_data, base_data)
            + _apply_v1180_migrations(merged, user_data, base_data)
        )
    else:
        merged = dict(base_data)
        migrations = []

    yt = merged.setdefault("youtube", {})
    yt.setdefault("expected_channel_id", DEFAULT_EXPECTED_CHANNEL_ID)
    yt.setdefault("default_privacy_status", "private")
    yt.setdefault("default_made_for_kids", False)
    yt.setdefault("require_approval", True)
    yt.setdefault("scopes", list(DEFAULT_SCOPES))

    video = merged.setdefault("video", {})
    video.setdefault("cli_module", "lyricsync.cli")
    video.setdefault("default_encoder", "auto")
    video.setdefault("default_size", DEFAULT_SIZE)

    persona_data: dict[str, Any] = {}
    if persona_path is not None:
        p_path = resolve_path(persona_path, root)
        if not p_path.exists():
            raise ConfigError(f"지정한 페르소나 파일을 찾을 수 없습니다: {p_path}")
        persona_data = _read_json(p_path)
    else:
        cfg_persona = resolve_path(
            merged.get("paths", {}).get("persona_file", "config/persona.aki.json"),
            root,
        )
        example_persona = root / "config" / "persona.aki.example.json"
        if cfg_persona.exists():
            persona_data = _read_json(cfg_persona)
        elif example_persona.exists():
            persona_data = _read_json(example_persona)

    cfg = AgentConfig(base_dir=root, raw=merged, persona=persona_data, migrations=migrations)
    validate_config(cfg)
    if ensure_dirs:
        cfg.ensure_runtime_dirs()
    return cfg


def update_remote_jobs_config(
    base_dir: str | Path | None = None,
    *,
    config_path: str | Path | None = None,
    enabled: bool | None = None,
    remote_jobs_dir: str | None = None,
    poll_interval_sec: float | None = None,
    allow_markdown_mailbox: bool | None = None,
    max_prompt_chars: int | None = None,
    allow_shutdown: bool | None = None,
    skydive_url: str | None = None,
) -> dict[str, Any]:
    """v0.9.0: `config/agent.json`의 `remote_jobs`만 안전하게 바꿔 저장한다.

    기존 사용자 설정(`voice.gpt_sovits.*`, `file_access.*`, `skydive.*`, `progress.*` 등)은
    그대로 보존하고, 전달된 키만 덮어쓴다. `agent.json`이 없으면 `agent.example.json`을
    기초로 새로 만든다. 반환값은 실제로 바뀐 `remote_jobs` 항목 dict.
    """
    root = Path(base_dir).resolve() if base_dir else Path(__file__).resolve().parent.parent
    example_path = root / "config" / "agent.example.json"
    if not example_path.exists():
        pkg_example = Path(__file__).resolve().parent.parent / "config" / "agent.example.json"
        if pkg_example.exists():
            example_path = pkg_example
    example_data: dict[str, Any] = _read_json(example_path) if example_path.exists() else {}
    target = resolve_path(config_path, root) if config_path is not None else (root / "config" / "agent.json")
    data: dict[str, Any] = _read_json(target) if target.exists() else dict(example_data)

    rj = data.get("remote_jobs")
    if not isinstance(rj, dict):
        rj = {}
        data["remote_jobs"] = rj

    changes: dict[str, Any] = {}
    if enabled is not None:
        rj["enabled"] = bool(enabled)
        changes["enabled"] = bool(enabled)
    if remote_jobs_dir is not None:
        clean_dir = str(remote_jobs_dir).strip()
        rj["remote_jobs_dir"] = clean_dir
        changes["remote_jobs_dir"] = clean_dir
    if poll_interval_sec is not None:
        val = max(0.5, float(poll_interval_sec))
        rj["poll_interval_sec"] = val
        changes["poll_interval_sec"] = val
    if allow_markdown_mailbox is not None:
        rj["allow_markdown_mailbox"] = bool(allow_markdown_mailbox)
        changes["allow_markdown_mailbox"] = bool(allow_markdown_mailbox)
    if max_prompt_chars is not None:
        val_i = max(100, int(max_prompt_chars))
        rj["max_prompt_chars"] = val_i
        changes["max_prompt_chars"] = val_i
    if allow_shutdown is not None:
        rj["allow_shutdown"] = bool(allow_shutdown)
        changes["allow_shutdown"] = bool(allow_shutdown)
    if skydive_url is not None:
        clean_url = str(skydive_url).strip().rstrip("/")
        rj["skydive_url"] = clean_url
        changes["skydive_url"] = clean_url

    _migrate_v1154_rounds_on_save(data, example_data)
    _migrate_v1160_roots_on_save(data)
    _migrate_v1180_models_on_save(data, example_data)
    new_version = str(example_data.get("version") or "").strip()
    if new_version:
        data["version"] = new_version

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(str(tmp), str(target))
    return changes


def update_remote_api_config(
    base_dir: str | Path | None = None,
    *,
    config_path: str | Path | None = None,
    enabled: bool | None = None,
    host: str | None = None,
    port: int | None = None,
    token: str | None = None,
) -> dict[str, Any]:
    """v1.15.3: `config/agent.json`의 `remote_api`만 안전하게 바꿔 저장한다(원격 우체통 `remote.enable`용).

    - 기존 사용자 설정(`voice.*`, `brain.*`, `skydive.*`, `remote_jobs.*`, `remote_api.*`의 다른 키 등)은 100% 보존한다.
    - `host`는 `validate_bind_host`로 검증한다 — `0.0.0.0`·`::`·공인 IP는 `ConfigError`로 거부한다.
    - `token`은 비밀값이라 반환값(`changes`)에 값을 넣지 않고 `token_set: True`만 남긴다.
    - `agent.json`이 없으면 `agent.example.json`을 기초로 새로 만든다.
    """
    root = Path(base_dir).resolve() if base_dir else Path(__file__).resolve().parent.parent
    example_path = root / "config" / "agent.example.json"
    if not example_path.exists():
        pkg_example = Path(__file__).resolve().parent.parent / "config" / "agent.example.json"
        if pkg_example.exists():
            example_path = pkg_example
    example_data: dict[str, Any] = _read_json(example_path) if example_path.exists() else {}
    target = resolve_path(config_path, root) if config_path is not None else (root / "config" / "agent.json")
    data: dict[str, Any] = _read_json(target) if target.exists() else dict(example_data)

    ra = data.get("remote_api")
    if not isinstance(ra, dict):
        ra = {}
        data["remote_api"] = ra

    changes: dict[str, Any] = {}
    if enabled is not None:
        ra["enabled"] = bool(enabled)
        changes["enabled"] = bool(enabled)
    if host is not None:
        from aki_agent.remote_api import RemoteAPIError, validate_bind_host

        try:
            clean_host = validate_bind_host(
                str(host),
                allow_tailscale=bool(ra.get("allow_tailscale", True)),
                allow_lan=bool(ra.get("allow_lan", False)),
            )
        except RemoteAPIError as exc:
            raise ConfigError(str(exc)) from exc
        ra["host"] = clean_host
        changes["host"] = clean_host
    if port is not None:
        try:
            p_val = int(port)
        except (TypeError, ValueError) as exc:
            raise ConfigError("remote_api.port는 정수여야 합니다.") from exc
        if not (0 <= p_val <= 65535):
            raise ConfigError("remote_api.port는 0~65535 사이 정수여야 합니다.")
        ra["port"] = p_val
        changes["port"] = p_val
    if token is not None:
        clean_tok = str(token).strip()
        if clean_tok:
            ra["token"] = clean_tok
            changes["token_set"] = True

    _migrate_v1154_rounds_on_save(data, example_data)
    _migrate_v1160_roots_on_save(data)
    _migrate_v1180_models_on_save(data, example_data)
    new_version = str(example_data.get("version") or "").strip()
    if new_version:
        data["version"] = new_version

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(str(tmp), str(target))
    return changes


def update_hud_config(
    base_dir: str | Path | None = None,
    *,
    config_path: str | Path | None = None,
    mini_widget_enabled: bool | None = None,
    always_on_top: bool | None = None,
    click_through: bool | None = None,
    widget_x: int | None = None,
    widget_y: int | None = None,
    topmost_refresh_ms: int | None = None,
    avatar_path: str | None = None,
    position_version: int | None = None,
    clear_widget_position: bool = False,
) -> dict[str, Any]:
    """v1.11.0: `config/agent.json`의 `hud` 섹션만 안전하게 바꿔 저장한다.

    기존 사용자 설정(다른 키 전부)은 보존하고 전달된 키만 덮어쓴다. `agent.json`이 없으면
    `agent.example.json`을 기초로 새로 만든다. 반환값은 실제로 바뀐 `hud` 항목 dict.
    v1.11.1: `avatar_path`(빈 문자열=번들 아키 초상) 선택 항목 추가.
    """
    root = Path(base_dir).resolve() if base_dir else Path(__file__).resolve().parent.parent
    example_path = root / "config" / "agent.example.json"
    if not example_path.exists():
        pkg_example = Path(__file__).resolve().parent.parent / "config" / "agent.example.json"
        if pkg_example.exists():
            example_path = pkg_example
    example_data: dict[str, Any] = _read_json(example_path) if example_path.exists() else {}
    target = resolve_path(config_path, root) if config_path is not None else (root / "config" / "agent.json")
    data: dict[str, Any] = _read_json(target) if target.exists() else dict(example_data)

    hud = data.get("hud")
    if not isinstance(hud, dict):
        hud = {}
        data["hud"] = hud

    changes: dict[str, Any] = {}
    if mini_widget_enabled is not None:
        hud["mini_widget_enabled"] = bool(mini_widget_enabled)
        changes["mini_widget_enabled"] = bool(mini_widget_enabled)
    if always_on_top is not None:
        hud["always_on_top"] = bool(always_on_top)
        changes["always_on_top"] = bool(always_on_top)
    if click_through is not None:
        hud["click_through"] = bool(click_through)
        changes["click_through"] = bool(click_through)
    if widget_x is not None:
        hud["widget_x"] = int(widget_x)
        changes["widget_x"] = int(widget_x)
    if widget_y is not None:
        hud["widget_y"] = int(widget_y)
        changes["widget_y"] = int(widget_y)
    # v1.12.1: 저장 위치 비우기(위젯 위치 초기화·레거시 우하단 자동 좌표 이전) — null로 저장
    if clear_widget_position:
        hud["widget_x"] = None
        hud["widget_y"] = None
        changes["widget_x"] = None
        changes["widget_y"] = None
    # v1.12.1: 위치 규칙 버전(v1.11.x 레거시 우하단 자동 좌표 1회 이전 판별)
    if position_version is not None:
        val_pv = max(0, int(position_version))
        hud["position_version"] = val_pv
        changes["position_version"] = val_pv
    if topmost_refresh_ms is not None:
        val_ms = int(max(100, min(10000, int(topmost_refresh_ms))))
        hud["topmost_refresh_ms"] = val_ms
        changes["topmost_refresh_ms"] = val_ms
    if avatar_path is not None:
        val_avatar = str(avatar_path).strip()[:512]
        hud["avatar_path"] = val_avatar
        changes["avatar_path"] = val_avatar

    _migrate_v1154_rounds_on_save(data, example_data)
    _migrate_v1160_roots_on_save(data)
    _migrate_v1180_models_on_save(data, example_data)
    new_version = str(example_data.get("version") or "").strip()
    if new_version:
        data["version"] = new_version

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(str(tmp), str(target))
    return changes


def _edit_json_target(
    base_dir: str | Path | None,
    config_path: str | Path | None,
) -> tuple[Path, dict[str, Any], dict[str, Any]]:
    """v1.13.0: `config/agent.json`(없으면 example 기초)을 읽어 편집 대상을 돌려준다."""
    root = Path(base_dir).resolve() if base_dir else Path(__file__).resolve().parent.parent
    example_path = root / "config" / "agent.example.json"
    if not example_path.exists():
        pkg_example = Path(__file__).resolve().parent.parent / "config" / "agent.example.json"
        if pkg_example.exists():
            example_path = pkg_example
    example_data: dict[str, Any] = _read_json(example_path) if example_path.exists() else {}
    target = resolve_path(config_path, root) if config_path is not None else (root / "config" / "agent.json")
    data: dict[str, Any] = _read_json(target) if target.exists() else dict(example_data)
    return target, data, example_data


def _write_json_atomic(target: Path, data: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(str(tmp), str(target))


def update_voice_output_volume(
    base_dir: str | Path | None = None,
    *,
    config_path: str | Path | None = None,
    value: Any,
) -> float:
    """v1.19.2: `config/agent.json`의 `voice.output_volume`만 원자적으로 바꿔 저장한다.

    - 다른 설정(`brain.ollama_model` · `remote_api.token` · 나머지 voice 키 등)은 100% 그대로 보존한다.
    - 0.0~1.5 범위 밖 숫자는 클램프하고, 잘못된 타입(bool·문자열·NaN 등)은 ConfigError를 올린다.
    - 토큰·비밀값·설정 본문은 로그에 남기지 않는다.
    - `agent.json`이 없으면 `agent.example.json`을 기초로 새로 만들고, 있으면 있던 파일의 키만 고친다.
    """
    from aki_agent.voice import coerce_output_volume

    try:
        vol = coerce_output_volume(value)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    target, data, _example_data = _edit_json_target(base_dir, config_path)
    voice = data.get("voice")
    if not isinstance(voice, dict):
        voice = {}
        data["voice"] = voice
    voice["output_volume"] = vol
    _write_json_atomic(target, data)
    return vol


def update_persona_tone(
    base_dir: str | Path | None = None,
    *,
    config_path: str | Path | None = None,
    tone: str,
) -> str:
    """v1.13.0: `config/agent.json`의 최상위 `persona_tone`만 바꿔 저장한다(default/friendly/night)."""
    clean = str(tone or "").strip().lower()
    if clean not in ("default", "friendly", "night"):
        raise ConfigError("persona_tone은 default/friendly/night 중 하나여야 합니다.")
    target, data, example_data = _edit_json_target(base_dir, config_path)
    data["persona_tone"] = clean
    _migrate_v1154_rounds_on_save(data, example_data)
    _migrate_v1160_roots_on_save(data)
    _migrate_v1180_models_on_save(data, example_data)
    new_version = str(example_data.get("version") or "").strip()
    if new_version:
        data["version"] = new_version
    _write_json_atomic(target, data)
    return clean


def update_discord_proxy_config(
    base_dir: str | Path | None = None,
    *,
    config_path: str | Path | None = None,
    enabled: bool | None = None,
    wake_word: str | None = None,
    wake_phrases: list[str] | tuple[str, ...] | str | None = None,
    llm_model: str | None = None,
    stt_backend: str | None = None,
    listen_device: str | None = None,
    speak_device: str | None = None,
    sample_rate: int | None = None,
    owner_wake_enabled: bool | None = None,
    owner_nicknames: list[str] | tuple[str, ...] | str | None = None,
    owner_display_name: str | None = None,
    away_mode: bool | None = None,
    away_reply: str | None = None,
    away_cooldown_sec: int | None = None,
    follow_up_sec: int | None = None,
    follow_up_max: int | None = None,
    max_reply_chars: int | None = None,
) -> dict[str, Any]:
    """v1.13.0: `config/agent.json`의 `discord_proxy` 섹션만 안전하게 바꿔 저장한다(다른 키 보존)."""
    target, data, example_data = _edit_json_target(base_dir, config_path)
    dp = data.get("discord_proxy")
    if not isinstance(dp, dict):
        dp = {}
        data["discord_proxy"] = dp
    changes: dict[str, Any] = {}
    if enabled is not None:
        dp["enabled"] = bool(enabled)
        changes["enabled"] = bool(enabled)
    if wake_word is not None:
        val = str(wake_word).strip()[:40]
        if not val:
            raise ConfigError("discord_proxy.wake_word는 비어 있을 수 없습니다.")
        dp["wake_word"] = val
        changes["wake_word"] = val
    if wake_phrases is not None:
        # v1.19.3: 선택적 호출어 변형 목록. 빈 목록이면 기본값(기본 호출어일 때만 변형 6개)으로 되돌린다.
        if isinstance(wake_phrases, str):
            raw_items: list[Any] = wake_phrases.replace("\n", ",").split(",")
        elif isinstance(wake_phrases, (list, tuple)):
            raw_items = list(wake_phrases)
        else:
            raise ConfigError("discord_proxy.wake_phrases는 문자열 목록이어야 합니다.")
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in raw_items:
            if isinstance(item, str):
                text = item.strip()[:40]
                key = "".join(text.split()).lower()
                if text and key not in seen:
                    seen.add(key)
                    cleaned.append(text)
        dp["wake_phrases"] = cleaned[:24]
        changes["wake_phrases"] = list(dp["wake_phrases"])
    if llm_model is not None:
        val = str(llm_model).strip()[:120] or "qwen2.5:7b"
        dp["llm_model"] = val
        changes["llm_model"] = val
    if stt_backend is not None:
        sb = str(stt_backend).strip().lower().replace("-", "_")
        if sb not in ("auto", "speech_recognition", "faster_whisper"):
            raise ConfigError("discord_proxy.stt_backend는 auto/speech_recognition/faster_whisper 중 하나여야 합니다.")
        dp["stt_backend"] = sb
        changes["stt_backend"] = sb
    if listen_device is not None:
        val = str(listen_device).strip()[:200]
        dp["listen_device"] = val
        changes["listen_device"] = val
    if speak_device is not None:
        val = str(speak_device).strip()[:200]
        dp["speak_device"] = val
        changes["speak_device"] = val
    if sample_rate is not None:
        try:
            sr = int(sample_rate)
        except (TypeError, ValueError) as exc:
            raise ConfigError("discord_proxy.sample_rate는 8000~48000 사이 정수여야 합니다.") from exc
        if not (8000 <= sr <= 48000):
            raise ConfigError("discord_proxy.sample_rate는 8000~48000 사이 정수여야 합니다.")
        dp["sample_rate"] = sr
        changes["sample_rate"] = sr
    # v1.20.0: 슈퍼 대리 모드 — 이름 호출어(닉네임)·자리비움 안내·연속 대화
    if owner_wake_enabled is not None:
        dp["owner_wake_enabled"] = bool(owner_wake_enabled)
        changes["owner_wake_enabled"] = bool(owner_wake_enabled)
    if owner_nicknames is not None:
        from aki_agent.discord_proxy import normalize_nicknames

        cleaned = normalize_nicknames(owner_nicknames)
        dp["owner_nicknames"] = cleaned
        changes["owner_nicknames"] = list(cleaned)
    if owner_display_name is not None:
        val = str(owner_display_name).strip()[:16]
        if not val:
            raise ConfigError("discord_proxy.owner_display_name은 비어 있을 수 없습니다.")
        dp["owner_display_name"] = val
        changes["owner_display_name"] = val
    if away_mode is not None:
        dp["away_mode"] = bool(away_mode)
        changes["away_mode"] = bool(away_mode)
    if away_reply is not None:
        val = str(away_reply).strip()[:200]
        if not val:
            raise ConfigError("discord_proxy.away_reply는 비어 있을 수 없습니다.")
        dp["away_reply"] = val
        changes["away_reply"] = val
    for key, lo, hi in (
        ("away_cooldown_sec", 0, 600),
        ("follow_up_sec", 0, 120),
        ("follow_up_max", 0, 10),
        ("max_reply_chars", 60, 600),
    ):
        raw_val = {
            "away_cooldown_sec": away_cooldown_sec,
            "follow_up_sec": follow_up_sec,
            "follow_up_max": follow_up_max,
            "max_reply_chars": max_reply_chars,
        }[key]
        if raw_val is None:
            continue
        try:
            num = int(raw_val)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"discord_proxy.{key}는 {lo}~{hi} 사이 정수여야 합니다.") from exc
        if not (lo <= num <= hi):
            raise ConfigError(f"discord_proxy.{key}는 {lo}~{hi} 사이 정수여야 합니다.")
        dp[key] = num
        changes[key] = num
    _migrate_v1154_rounds_on_save(data, example_data)
    _migrate_v1160_roots_on_save(data)
    _migrate_v1180_models_on_save(data, example_data)
    new_version = str(example_data.get("version") or "").strip()
    if new_version:
        data["version"] = new_version
    _write_json_atomic(target, data)
    return changes


def update_agent_preferences(
    base_dir: str | Path | None = None,
    *,
    config_path: str | Path | None = None,
    concise_mode: bool | None = None,
    browser_backend: str | None = None,
) -> dict[str, Any]:
    """v1.13.0: `brain.concise_mode` · `tools.browser_backend` 같은 단일 환경설정 값을 안전하게 저장한다."""
    target, data, example_data = _edit_json_target(base_dir, config_path)
    changes: dict[str, Any] = {}
    if concise_mode is not None:
        brain = data.get("brain")
        if not isinstance(brain, dict):
            brain = {}
            data["brain"] = brain
        brain["concise_mode"] = bool(concise_mode)
        changes["concise_mode"] = bool(concise_mode)
    if browser_backend is not None:
        bb = str(browser_backend).strip().lower()
        if bb not in ("auto", "obscura", "playwright", "stdlib"):
            raise ConfigError("tools.browser_backend는 auto/obscura/playwright/stdlib 중 하나여야 합니다.")
        tools = data.get("tools")
        if not isinstance(tools, dict):
            tools = {}
            data["tools"] = tools
        tools["browser_backend"] = bb
        changes["browser_backend"] = bb
    _migrate_v1154_rounds_on_save(data, example_data)
    _migrate_v1160_roots_on_save(data)
    _migrate_v1180_models_on_save(data, example_data)
    new_version = str(example_data.get("version") or "").strip()
    if new_version:
        data["version"] = new_version
    _write_json_atomic(target, data)
    return changes
