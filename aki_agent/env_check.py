"""aki-agent v0.7.1 통합 실행 환경 점검 모듈 (CLI·트레이·frozen .exe 공용, 한국어 안내)."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable
from urllib.error import URLError
from urllib.request import Request, urlopen

from aki_agent import __version__ as PACKAGE_VERSION
from aki_agent.updater import check_for_update


def default_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        if exe_dir.name.lower() == "dist" and (exe_dir.parent / "config").exists():
            return exe_dir.parent
        return exe_dir
    return Path(__file__).resolve().parent.parent


def load_agent_config_dict(base_dir: Path | None = None) -> dict[str, Any]:
    root = Path(base_dir).resolve() if base_dir else default_base_dir()
    example_path = root / "config" / "agent.example.json"
    local_path = root / "config" / "agent.json"
    base_data: dict[str, Any] = {}
    if example_path.exists():
        try:
            loaded = json.loads(example_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                base_data = loaded
        except Exception:
            base_data = {}
    if local_path.exists():
        try:
            user = json.loads(local_path.read_text(encoding="utf-8"))
            if isinstance(user, dict):
                return _deep_merge(base_data, user)
        except Exception:
            pass
    return base_data


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = v
    return merged


def resolve_repo_path(repo_path_str: str, base_dir: Path | None = None) -> Path | None:
    if not repo_path_str:
        return None
    root = Path(base_dir).resolve() if base_dir else default_base_dir()
    repo_path = Path(os.path.expanduser(repo_path_str))
    if not repo_path.is_absolute():
        repo_path = (root / repo_path).resolve()
    return repo_path


def resolve_video_python(repo_path: Path | None, configured: str) -> str:
    if configured.strip():
        return configured.strip()
    if repo_path is not None:
        candidates = (
            repo_path / ".venv" / "Scripts" / "python.exe",
            repo_path / ".venv" / "bin" / "python",
        )
        for cand in candidates:
            if cand.exists():
                return str(cand)
    return sys.executable


def check_python() -> tuple[bool, str]:
    v = sys.version_info
    ver = f"{v.major}.{v.minor}.{v.micro}"
    if v >= (3, 10):
        return True, f"Python {ver} (권장 3.11.x)"
    return False, f"Python {ver} - 3.10 이상이 필요합니다 (권장 3.11.x)."


def check_binary(name: str, label: str) -> tuple[bool, str]:
    found = shutil.which(name)
    if found:
        return True, f"{label}: 설치됨 ({found})"
    return False, f"{label}: PATH에서 찾을 수 없습니다."


def check_ollama(host: str, configured_model: str = "qwen2.5:7b") -> tuple[bool, str]:
    url = str(host or "http://127.0.0.1:11434").rstrip("/") + "/api/tags"
    try:
        req = Request(url, headers={"User-Agent": f"aki-agent-env-check/{PACKAGE_VERSION}"})
        with urlopen(req, timeout=2.5) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                models = [str(m.get("name", "")) for m in data.get("models", []) if m.get("name")]
                if models:
                    preview = ", ".join(models[:5])
                    if configured_model and not any(
                        m == configured_model or m.startswith(configured_model + ":") for m in models
                    ):
                        return (
                            False,
                            f"Ollama: 실행 중 ({host}) / 설정 모델 '{configured_model}' 미설치 "
                            f"(설치됨: {preview}) - 'ollama pull {configured_model}' 실행 필요",
                        )
                    return True, f"Ollama: 실행 중 ({host}) / 설정 모델 '{configured_model}' 확인 (설치: {preview})"
                return (
                    False,
                    f"Ollama: 실행 중 ({host}) / 설치된 모델이 없습니다 ('ollama pull {configured_model}' 필요).",
                )
    except (URLError, TimeoutError, OSError, ValueError):
        pass
    return False, f"Ollama: 연결 불가 ({host}) - Ollama 데스크톱 앱 실행 여부를 확인하세요."


def check_module(mod_name: str, label: str) -> tuple[bool, str]:
    spec = importlib.util.find_spec(mod_name)
    if spec is not None:
        return True, f"{label}: 설치됨"
    return False, f"{label}: 미설치 (install.bat 또는 pip install -r requirements.txt 실행)"


def check_video_repo(repo_path: Path | None) -> tuple[bool, str]:
    if repo_path is None:
        return False, "audio-video-program-: config에 video.repo_path가 비어 있습니다."
    cli_py = repo_path / "lyricsync" / "cli.py"
    if repo_path.exists() and cli_py.exists():
        return True, f"audio-video-program-: 확인됨 ({repo_path})"
    if repo_path.exists():
        return False, f"audio-video-program-: 폴더는 존재하나 lyricsync/cli.py를 찾지 못했습니다 ({repo_path})"
    return False, f"audio-video-program-: 경로 없음 ({repo_path}) - config/agent.json의 video.repo_path를 수정하세요."


def check_video_pyside6(python_exe: str) -> tuple[bool, str]:
    if getattr(sys, "frozen", False) and Path(python_exe).resolve() == Path(sys.executable).resolve():
        spec = importlib.util.find_spec("PySide6")
        if spec is not None:
            return True, "영상 렌더/트레이 PySide6: 내장 확인됨"
        return False, "영상 렌더/트레이 PySide6: 찾을 수 없습니다."
    try:
        proc = subprocess.run(
            [python_exe, "-c", "import PySide6.QtGui; print('ok')"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
        if proc.returncode == 0:
            return True, f"영상 렌더 인터프리터 PySide6: 사용 가능 ({python_exe})"
        detail = (proc.stderr or proc.stdout).strip().splitlines()
        short = detail[-1] if detail else f"exit={proc.returncode}"
        return (
            False,
            f"영상 렌더 인터프리터 PySide6: 불러오기 실패 ({python_exe}) - {short}. "
            "audio-video-program-/.venv에 PySide6를 설치하거나 config/agent.json의 video.python_executable을 지정하세요.",
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"영상 렌더 인터프리터 PySide6: 실행 실패 ({python_exe}) - {exc}"


def check_youtube_secrets(secrets_path_str: str, base_dir: Path | None = None) -> tuple[bool, str]:
    root = Path(base_dir).resolve() if base_dir else default_base_dir()
    p = Path(secrets_path_str)
    if not p.is_absolute():
        p = (root / p).resolve()
    if p.exists():
        return True, f"YouTube OAuth 파일: 확인됨 ({p.name})"
    return False, f"YouTube OAuth 파일: 없음 ({p}) - 업로드/댓글 연동 전 Google Cloud에서 client_secrets.json을 배치하세요."


def check_gpt_sovits_ref(cfg: dict[str, Any], base_dir: Path | None = None) -> tuple[bool, str]:
    root = Path(base_dir).resolve() if base_dir else default_base_dir()
    voice = cfg.get("voice", {}) if isinstance(cfg.get("voice", {}), dict) else {}
    gs = voice.get("gpt_sovits", {}) if isinstance(voice.get("gpt_sovits", {}), dict) else {}
    ref = str(gs.get("ref_audio_path", "assets/18_ref_cut.wav") or "assets/18_ref_cut.wav")
    p = Path(ref).expanduser()
    if not p.is_absolute():
        p = (root / p).resolve()

    default_ref = (root / "assets" / "18_ref_cut.wav").resolve()
    provider = str(voice.get("provider", "")).lower()
    gpt_enabled = bool(gs.get("enabled", False))
    active = (
        provider in ("gpt_sovits", "gpt-sovits", "auto")
        or (provider == "edge_tts" and gpt_enabled)
        or (not provider and gpt_enabled)
    )

    weights_notes: list[str] = []
    missing_weights: list[str] = []
    for label, key in (("SoVITS(.pth)", "sovits_weights_path"), ("GPT(.ckpt)", "gpt_weights_path")):
        raw_w = str(gs.get(key, "") or "").strip()
        if raw_w:
            wp = Path(raw_w).expanduser()
            if wp.exists():
                weights_notes.append(f"{label}={wp.name}")
            else:
                missing_weights.append(f"{label} 없음({wp.name})")

    extra_note = ""
    if weights_notes:
        extra_note += " / 가중치: " + ", ".join(weights_notes)
    if missing_weights:
        extra_note += " / 경고: " + ", ".join(missing_weights)

    if p.exists():
        base_msg = f"GPT-SoVITS 레퍼런스: 확인됨 ({p.name}, {p.stat().st_size:,}B)"
        if p != default_ref:
            base_msg += f" / 기본 18_ref_cut.wav={'있음' if default_ref.exists() else '없음'}"
        if not active:
            base_msg += " (현재 provider는 edge_tts)"
        if missing_weights:
            return False, base_msg + extra_note
        return True, base_msg + extra_note
    if active:
        return (
            False,
            f"GPT-SoVITS 레퍼런스: 없음 ({p}) - assets/18_ref_cut.wav 존재 여부를 확인하세요." + extra_note,
        )
    return True, f"GPT-SoVITS 레퍼런스: 없음 ({p}) - 현재 provider는 edge_tts입니다." + extra_note


def check_gpt_sovits_server(cfg: dict[str, Any]) -> tuple[bool, str]:
    voice = cfg.get("voice", {}) if isinstance(cfg.get("voice", {}), dict) else {}
    gs = voice.get("gpt_sovits", {}) if isinstance(voice.get("gpt_sovits", {}), dict) else {}
    api_url = str(gs.get("api_url", "http://127.0.0.1:9880")).rstrip("/")
    srv = gs.get("server", {}) if isinstance(gs.get("server", {}), dict) else {}
    install_dir = str(srv.get("install_dir", "") or "").strip()
    auto_start = bool(srv.get("auto_start", True))

    try:
        req = Request(api_url + "/docs", headers={"User-Agent": f"aki-agent-env-check/{PACKAGE_VERSION}"})
        with urlopen(req, timeout=2.0) as resp:
            if resp.status == 200:
                return True, f"GPT-SoVITS API 서버: 실행 중 ({api_url})"
    except Exception as exc:  # HTTPError 포함: 서버가 떠 있으면 연결은 가능
        if type(exc).__name__ == "HTTPError":
            return True, f"GPT-SoVITS API 서버: 응답 있음 ({api_url})"

    auto_note = ""
    if auto_start:
        if install_dir and Path(install_dir).expanduser().exists():
            auto_note = f" (자동 시작 준비됨: {install_dir})"
        else:
            auto_note = " (자동 시작을 쓰려면 트레이 설정에서 GPT-SoVITS 폴더를 지정하세요)"
    return False, (
        f"GPT-SoVITS API 서버: 연결 불가 ({api_url}) - 꺼져 있으면 edge_tts로 자동 폴백됩니다.{auto_note}"
    )


def check_fallback_api_key(cfg: dict[str, Any]) -> tuple[bool, str]:
    brain = cfg.get("brain", {}) if isinstance(cfg.get("brain", {}), dict) else {}
    fb = brain.get("fallback_api", {}) if isinstance(brain.get("fallback_api", {}), dict) else {}
    env_name = str(fb.get("api_key_env", "GEMINI_API_KEY") or "GEMINI_API_KEY")
    model = str(fb.get("model", "gemini-3.5-flash-lite") or "gemini-3.5-flash-lite")
    if not bool(fb.get("enabled", False)):
        return True, "하이브리드 외부 API: 비활성 (enabled=false)"
    if os.environ.get(env_name, "").strip():
        return True, f"하이브리드 외부 API 키: 환경 변수 {env_name} 설정됨 (값은 표시하지 않음, 모델 {model})"
    return False, (
        f"하이브리드 외부 API 키: 환경 변수 {env_name} 미설정 - 없어도 로컬 Ollama만으로 동작합니다. "
        "무료 키 발급: https://aistudio.google.com/apikey"
    )


def check_wake_word(
    cfg: dict[str, Any],
    *,
    find_spec: Callable[[str], Any] | None = None,
    audio_probe: Callable[[], tuple[bool, str]] | None = None,
    device_probe: Callable[[], list[Any]] | None = None,
) -> tuple[bool, str]:
    """'아키야' 호출어(마이크 호출) 설정·STT 백엔드·오디오 입력 장치를 정직하게 점검한다.

    v0.7.1: 현재 사용 중인 입력 장치 이름을 `오디오 입력: 마이크 N개 → 사용 중: <장치명>`으로
    표시하고, PC 소리를 되돌려 받는 가상 장치(Playback Mix 등)이면 경고와 함께 [WARN]으로 낸다.
    """
    from aki_agent.wake_word import (
        LOOPBACK_DEVICE_WARNING,
        WakeWordConfig,
        is_loopback_device_name,
        list_audio_input_devices,
        probe_audio_inputs,
        resolve_input_device_name,
        resolve_stt_backend,
    )

    wake_raw = cfg.get("wake_word", {}) if isinstance(cfg.get("wake_word", {}), dict) else {}
    wc = WakeWordConfig.from_dict(wake_raw)
    if not wc.enabled:
        return True, "음성 호출('아키야'): 비활성 (wake_word.enabled=false) - 트레이 메뉴에서 켤 수 있습니다."

    backend_name, backend_msg = resolve_stt_backend(wc.stt_backend, find_spec=find_spec)
    probe = audio_probe or probe_audio_inputs
    try:
        audio_ok, audio_msg = probe()
    except Exception as exc:
        audio_ok, audio_msg = False, f"마이크 조회 실패 ({exc})"

    loopback_name = ""
    if audio_ok:
        try:
            devices = list((device_probe or list_audio_input_devices)())
        except Exception:
            devices = []
        effective_name, fell_back = resolve_input_device_name(wc.input_device, devices)
        if not effective_name and wc.input_device:
            effective_name = wc.input_device
        if effective_name:
            audio_msg = f"{audio_msg} → 사용 중: {effective_name}"
            if fell_back and devices:
                audio_msg += f" (지정한 '{wc.input_device}'를 찾지 못해 시스템 기본으로 폴백)"
        if is_loopback_device_name(effective_name):
            loopback_name = effective_name
            audio_msg += f" ⚠ {LOOPBACK_DEVICE_WARNING}"

    parts: list[str] = [f"음성 호출('아키야'): 켜짐 (자동 숨김 {wc.auto_hide_sec:g}초)"]
    if backend_name is not None:
        parts.append(f"STT={backend_name} ({wc.stt_backend})")
    else:
        parts.append(backend_msg)
    parts.append(f"오디오 입력: {audio_msg}" if audio_ok else f"[WARN] {audio_msg}")
    return bool(backend_name is not None and audio_ok and not loopback_name), " · ".join(parts)


def check_updater_channel(
    cfg: dict[str, Any],
    *,
    current_version: str | None = None,
    check_remote: bool = True,
    http_get: Callable[..., Any] | None = None,
) -> tuple[bool, str]:
    """자동 업데이트 채널 설정 및(선택 시) 최신 릴리즈 연결 상태를 한국어로 점검한다."""
    upd = cfg.get("updater", {}) if isinstance(cfg.get("updater", {}), dict) else {}
    enabled = bool(upd.get("enabled", False))
    manifest_url = str(upd.get("manifest_url", "") or "").strip()
    auto_apply = bool(upd.get("auto_apply", False))
    cur_ver = str(current_version or PACKAGE_VERSION).strip()

    if not enabled:
        return False, "업데이트 채널: 비활성(enabled=false) - 자동 업데이트를 쓰려면 트레이 설정에서 켜세요."
    if not manifest_url:
        return False, "업데이트 채널: 활성이나 manifest_url이 비어 있습니다. 설정에서 GitHub Releases API URL을 지정하세요."

    mode_str = f"enabled=true, auto_apply={'true' if auto_apply else 'false'}"
    if not check_remote:
        return True, f"업데이트 채널: 설정됨 ({mode_str}, URL={manifest_url})"

    probe_cfg = dict(upd)
    probe_cfg["timeout_sec"] = min(float(upd.get("timeout_sec", 4.0) or 4.0), 4.0)
    try:
        info = check_for_update(probe_cfg, cur_ver, http_get=http_get)
    except Exception as exc:
        return False, f"업데이트 채널: 설정됨 ({mode_str}) / 원격 확인 불가(오프라인 가능): {exc}"

    if info is None:
        return False, f"업데이트 채널: 응답 없음 ({manifest_url})"
    if info.has_update:
        sha_note = "SHA-256 있음" if info.sha256 else "SHA-256 누락(차단됨)"
        return True, f"업데이트 채널: 새 버전 {info.latest_version} 감지 (현재 v{cur_ver}, {mode_str}, {sha_note})"
    return True, f"업데이트 채널: 정상 연결 · 최신 버전 유지 중 (현재 v{cur_ver}, 원격 {info.latest_version}, {mode_str})"


def run_env_checks(
    base_dir: Path | None = None,
    cfg: dict[str, Any] | None = None,
    *,
    check_remote_updater: bool = True,
    updater_http_get: Callable[..., Any] | None = None,
) -> tuple[list[tuple[str, tuple[bool, str]]], bool]:
    root = Path(base_dir).resolve() if base_dir else default_base_dir()
    loaded_cfg = cfg if cfg is not None else load_agent_config_dict(root)
    brain_cfg = loaded_cfg.get("brain", {}) if isinstance(loaded_cfg.get("brain", {}), dict) else {}
    ollama_host = str(brain_cfg.get("ollama_host", "http://127.0.0.1:11434"))
    ollama_model = str(brain_cfg.get("ollama_model", "qwen2.5:7b"))
    video_cfg = loaded_cfg.get("video", {}) if isinstance(loaded_cfg.get("video", {}), dict) else {}
    repo_path = resolve_repo_path(str(video_cfg.get("repo_path", "")), root)
    video_python = resolve_video_python(repo_path, str(video_cfg.get("python_executable", "")))
    secrets_path = str(
        (loaded_cfg.get("youtube", {}) if isinstance(loaded_cfg.get("youtube", {}), dict) else {}).get(
            "client_secrets_file", "client_secrets.json"
        )
    )

    checks: list[tuple[str, tuple[bool, str]]] = [
        ("필수", check_python()),
        ("필수", check_binary("ffmpeg", "FFmpeg")),
        ("필수", check_binary("ffprobe", "FFprobe")),
        ("권장", check_ollama(ollama_host, ollama_model)),
        ("필수", check_module("edge_tts", "TTS (edge-tts)")),
        ("필수", check_module("requests", "HTTP (requests)")),
        ("권장", check_gpt_sovits_ref(loaded_cfg, root)),
        ("선택", check_gpt_sovits_server(loaded_cfg)),
        ("선택", check_fallback_api_key(loaded_cfg)),
        ("권장", check_wake_word(loaded_cfg)),
        (
            "권장",
            check_updater_channel(
                loaded_cfg,
                current_version=PACKAGE_VERSION,
                check_remote=check_remote_updater,
                http_get=updater_http_get,
            ),
        ),
        ("권장", check_module("googleapiclient", "YouTube API (google-api-python-client)")),
        ("권장", check_module("google_auth_oauthlib", "Google OAuth (google-auth-oauthlib)")),
        ("권장", check_video_repo(repo_path)),
        ("권장", check_video_pyside6(video_python)),
        ("선택", check_youtube_secrets(secrets_path, root)),
    ]
    required_failed = any((not ok and level == "필수") for level, (ok, _) in checks)
    return checks, required_failed


def format_env_report(
    base_dir: Path | None = None,
    cfg: dict[str, Any] | None = None,
    *,
    check_remote_updater: bool = True,
    updater_http_get: Callable[..., Any] | None = None,
) -> str:
    checks, required_failed = run_env_checks(
        base_dir=base_dir,
        cfg=cfg,
        check_remote_updater=check_remote_updater,
        updater_http_get=updater_http_get,
    )
    lines = [
        "=" * 60,
        f"aki-agent v{PACKAGE_VERSION} 실행 환경 점검 결과",
        "=" * 60,
    ]
    for level, (ok, msg) in checks:
        tag = "[OK]" if ok else ("[FAIL]" if level == "필수" else "[WARN]")
        lines.append(f"{tag:6s} ({level}) {msg}")
    lines.append("-" * 60)
    if required_failed:
        lines.append("안내: [FAIL] 항목을 먼저 해결해 주세요.")
    else:
        lines.append("안내: 필수 항목이 모두 정상입니다. [WARN] 항목은 해당 기능 사용 시 설정하세요.")
    return "\n".join(lines)


def main(base_dir: Path | None = None) -> int:
    checks, required_failed = run_env_checks(base_dir=base_dir)
    lines = [
        "=" * 60,
        f"aki-agent v{PACKAGE_VERSION} 실행 환경 점검 결과",
        "=" * 60,
    ]
    for level, (ok, msg) in checks:
        tag = "[OK]" if ok else ("[FAIL]" if level == "필수" else "[WARN]")
        lines.append(f"{tag:6s} ({level}) {msg}")
    lines.append("-" * 60)
    if required_failed:
        lines.append("안내: [FAIL] 항목을 먼저 해결해 주세요.")
        print("\n".join(lines))
        return 1
    lines.append("안내: 필수 항목이 모두 정상입니다. [WARN] 항목은 해당 기능 사용 시 설정하세요.")
    print("\n".join(lines))
    return 0
