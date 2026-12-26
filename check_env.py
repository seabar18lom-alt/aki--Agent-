"""aki-agent v0.3.0 환경 점검 스크립트 (한국어 안내)."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import Request, urlopen

BASE_DIR = Path(__file__).resolve().parent


def _load_agent_config() -> dict[str, Any]:
    for name in ("agent.json", "agent.example.json"):
        cfg_path = BASE_DIR / "config" / name
        if cfg_path.exists():
            try:
                return json.loads(cfg_path.read_text(encoding="utf-8"))
            except Exception:
                return {}
    return {}


def _resolve_repo_path(repo_path_str: str) -> Path | None:
    if not repo_path_str:
        return None
    repo_path = Path(os.path.expanduser(repo_path_str))
    if not repo_path.is_absolute():
        repo_path = (BASE_DIR / repo_path).resolve()
    return repo_path


def _resolve_video_python(repo_path: Path | None, configured: str) -> str:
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
        return True, f"Python {ver} (권장 3.11.9)"
    return False, f"Python {ver} - 3.10 이상이 필요합니다 (권장 3.11.9)."


def check_binary(name: str, label: str) -> tuple[bool, str]:
    found = shutil.which(name)
    if found:
        return True, f"{label}: 설치됨 ({found})"
    return False, f"{label}: PATH에서 찾을 수 없습니다."


def check_ollama(host: str) -> tuple[bool, str]:
    url = host.rstrip("/") + "/api/tags"
    try:
        req = Request(url, headers={"User-Agent": "aki-agent-env-check/0.3.0"})
        with urlopen(req, timeout=2.5) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                models = [m.get("name", "") for m in data.get("models", []) if m.get("name")]
                if models:
                    preview = ", ".join(models[:5])
                    return True, f"Ollama: 실행 중 ({host}) / 설치 모델: {preview}"
                return True, f"Ollama: 실행 중 ({host}) / 설치된 모델이 없습니다 (ollama pull 필요)."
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


def check_youtube_secrets(secrets_path_str: str) -> tuple[bool, str]:
    p = Path(secrets_path_str)
    if not p.is_absolute():
        p = (BASE_DIR / p).resolve()
    if p.exists():
        return True, f"YouTube OAuth 파일: 확인됨 ({p.name})"
    return False, f"YouTube OAuth 파일: 없음 ({p}) - 업로드/댓글 연동 전 Google Cloud에서 client_secrets.json을 배치하세요."


def check_gpt_sovits_ref(cfg: dict[str, Any]) -> tuple[bool, str]:
    voice = cfg.get("voice", {}) if isinstance(cfg.get("voice", {}), dict) else {}
    gs = voice.get("gpt_sovits", {}) if isinstance(voice.get("gpt_sovits", {}), dict) else {}
    ref = str(gs.get("ref_audio_path", "assets/aki_ref_10s.wav"))
    p = Path(ref)
    if not p.is_absolute():
        p = (BASE_DIR / p).resolve()
    provider = str(voice.get("provider", "")).lower()
    gpt_enabled = bool(gs.get("enabled", False))
    active = provider in ("gpt_sovits", "gpt-sovits", "auto") or (provider == "edge_tts" and gpt_enabled) or (not provider and gpt_enabled)
    if p.exists():
        return True, f"GPT-SoVITS 레퍼런스: 확인됨 ({p.name})" + ("" if active else " (현재 provider는 edge_tts)")
    if active:
        return False, f"GPT-SoVITS 레퍼런스: 없음 ({p}) - assets/aki_ref_10s.wav 파일을 확인하세요."
    return True, f"GPT-SoVITS 레퍼런스: 없음 ({p}) - 현재 provider는 edge_tts입니다."


def check_gpt_sovits_server(cfg: dict[str, Any]) -> tuple[bool, str]:
    voice = cfg.get("voice", {}) if isinstance(cfg.get("voice", {}), dict) else {}
    gs = voice.get("gpt_sovits", {}) if isinstance(voice.get("gpt_sovits", {}), dict) else {}
    api_url = str(gs.get("api_url", "http://127.0.0.1:9880")).rstrip("/")
    try:
        req = Request(api_url + "/docs", headers={"User-Agent": "aki-agent-env-check/0.3.0"})
        with urlopen(req, timeout=2.0) as resp:
            if resp.status == 200:
                return True, f"GPT-SoVITS API 서버: 실행 중 ({api_url})"
    except Exception as exc:  # HTTPError 포함: 서버가 떠 있으면 연결은 가능
        if type(exc).__name__ == "HTTPError":
            return True, f"GPT-SoVITS API 서버: 응답 있음 ({api_url})"
    return False, (
        f"GPT-SoVITS API 서버: 연결 불가 ({api_url}) - 꺼져 있으면 edge_tts로 자동 폴백됩니다. "
        "사용하려면 GPT-SoVITS의 api_v2.py(또는 API 서버 실행.bat)를 켜세요."
    )


def check_fallback_api_key(cfg: dict[str, Any]) -> tuple[bool, str]:
    brain = cfg.get("brain", {}) if isinstance(cfg.get("brain", {}), dict) else {}
    fb = brain.get("fallback_api", {}) if isinstance(brain.get("fallback_api", {}), dict) else {}
    env_name = str(fb.get("api_key_env", "GEMINI_API_KEY"))
    model = str(fb.get("model", "gemini-2.5-flash"))
    if not bool(fb.get("enabled", False)):
        return True, f"하이브리드 외부 API: 비활성 (enabled=false)"
    if os.environ.get(env_name, "").strip():
        return True, f"하이브리드 외부 API 키: 환경 변수 {env_name} 설정됨 (값은 표시하지 않음, 모델 {model})"
    return False, (
        f"하이브리드 외부 API 키: 환경 변수 {env_name} 미설정 - 없어도 로컬 Ollama만으로 동작합니다. "
        "무료 키 발급: https://aistudio.google.com/apikey"
    )


def main() -> int:
    cfg = _load_agent_config()
    ollama_host = cfg.get("brain", {}).get("ollama_host", "http://127.0.0.1:11434")
    video_cfg = cfg.get("video", {})
    repo_path = _resolve_repo_path(str(video_cfg.get("repo_path", "")))
    video_python = _resolve_video_python(repo_path, str(video_cfg.get("python_executable", "")))
    secrets_path = cfg.get("youtube", {}).get("client_secrets_file", "client_secrets.json")

    checks = [
        ("필수", check_python()),
        ("필수", check_binary("ffmpeg", "FFmpeg")),
        ("필수", check_binary("ffprobe", "FFprobe")),
        ("권장", check_ollama(ollama_host)),
        ("필수", check_module("edge_tts", "TTS (edge-tts)")),
        ("필수", check_module("requests", "HTTP (requests)")),
        ("권장", check_gpt_sovits_ref(cfg)),
        ("선택", check_gpt_sovits_server(cfg)),
        ("선택", check_fallback_api_key(cfg)),
        ("권장", check_module("googleapiclient", "YouTube API (google-api-python-client)")),
        ("권장", check_module("google_auth_oauthlib", "Google OAuth (google-auth-oauthlib)")),
        ("권장", check_video_repo(repo_path)),
        ("권장", check_video_pyside6(video_python)),
        ("선택", check_youtube_secrets(secrets_path)),
    ]

    print("=" * 60)
    print("aki-agent v0.3.0 실행 환경 점검 결과")
    print("=" * 60)

    required_failed = False
    for level, (ok, msg) in checks:
        tag = "[OK]" if ok else ("[FAIL]" if level == "필수" else "[WARN]")
        print(f"{tag:6s} ({level}) {msg}")
        if not ok and level == "필수":
            required_failed = True

    print("-" * 60)
    if required_failed:
        print("안내: [FAIL] 항목을 먼저 해결해 주세요.")
        return 1
    print("안내: 필수 항목이 모두 정상입니다. [WARN] 항목은 해당 기능 사용 시 설정하세요.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
