"""aki-agent v0.7.2 Windows 부트스트랩 런처 코어 (표준 라이브러리 전용).

목적
- 사용자가 평소처럼 실행 파일(또는 바로가기)을 켰을 때, **AkiAgent.exe가 뜨기 전에** 먼저
  GitHub 최신 릴리즈를 확인·다운로드(SHA-256 검증)·안전 추출하고, AkiAgent.exe가 실행 중이
  아닌 상태에서 파일을 교체한 뒤 새 버전을 실행한다.
- 실행 중인 AkiAgent.exe를 updater.bat으로 덮어쓰다 `python311.dll LoadLibrary` 오류 팝업이
  나던 문제(v0.7.1 제보)를 구조적으로 없앤다.

원칙
- 표준 라이브러리만 사용한다(PySide6·requests 없음). PyInstaller onefile `AkiAgentLauncher.exe`는
  이 모듈(`run_launcher.py`)만 번들하므로 가볍고 빠르다.
- 어떤 업데이트 단계가 실패해도(오프라인·API 오류·해시 불일치·잠금) 앱 실행은 계속된다.
  교체 도중 실패하면 `.backup_prev` 백업으로 원래 버전을 되돌린다.
- 사용자 데이터(`config/agent.json`, `config/persona.aki.json`, `memory/`, `outputs/`, `workspace/` 등)는
  절대 덮어쓰지 않는다.
- 이미 AkiAgent.exe가 실행 중이면 중복 실행으로 보고 업데이트·재실행 없이 조용히 종료한다.
- 앱 내 '업데이트 확인'이 남긴 `.update_pending.json` + `.update_staging`이 있으면 네트워크 없이도
  그 준비본을 먼저 적용한다.
- 실행 중인 런처 자신(dist/AkiAgentLauncher.exe)은 덮어쓸 수 없으므로 새 런처를 `.new`로 두고,
  새 런처의 `--self-replace` 모드 자식 프로세스가 기존 런처 종료 후 교체·앱 실행을 이어 받는다.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib import request as urlrequest
from urllib.error import HTTPError, URLError

APP_EXE_NAME = "AkiAgent.exe"
LAUNCHER_EXE_NAME = "AkiAgentLauncher.exe"
APP_EXE_REL = ("dist", APP_EXE_NAME)
LAUNCHER_EXE_REL = ("dist", LAUNCHER_EXE_NAME)
PENDING_FILE = ".update_pending.json"
STAGING_DIR = ".update_staging"
BACKUP_DIR = ".backup_prev"
LAUNCHER_NEW_SUFFIX = ".new"
LAUNCHER_UPDATE_FLAG = "--update-from-launcher"
SELF_REPLACE_FLAG = "--self-replace"
APPLY_RELAUNCH_FLAG = "--apply-pending-and-relaunch"
WAIT_PID_FLAG = "--wait-pid"
LAST_ERROR_FILE = ".update_last_error.json"
LAUNCH_APP_FLAG = "--skip-update-check"
LAUNCHER_ENV = "AKI_LAUNCHED_BY_LAUNCHER"
DEFAULT_MANIFEST_URL = "https://api.github.com/repos/seabar18lom-alt/aki--Agent-/releases/latest"
USER_AGENT = "aki-agent-launcher"
GITHUB_API_HEADERS = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"}
CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
# v0.8.0: 자동 핸드오버(임시 업데이터 사본)에서는 영구 런처 파일을 건드리지 않는다.
HANDOVER_PRESERVE_LAUNCHER_REL = ("dist/AkiAgentLauncher.exe",)
LOG_REL = ("outputs", "logs", "launcher.log")
LOG_MAX_BYTES = 512 * 1024

PRESERVE_PATHS = (
    "config/agent.json",
    "config/persona.aki.json",
    "memory",
    "outputs",
    "workspace",
    "inputs",
    "client_secrets.json",
    "token.json",
    "pending_actions.json",
    "upload_ledger.json",
    "api_usage.json",
    ".backup_prev",
    ".venv",
)

_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_SHA256_IN_TEXT_RE = re.compile(r"sha-?256\s*[:=]\s*`?([0-9a-fA-F]{64})`?", re.IGNORECASE)
_VERSION_IN_INIT_RE = re.compile(r"__version__\s*=\s*[\"']([^\"']+)[\"']")


class LauncherError(RuntimeError):
    """런처 단계 실패 예외."""


@dataclass
class UpdatePlan:
    current_version: str
    latest_version: str
    download_url: str
    sha256: str
    has_update: bool = False
    notes: str = ""


@dataclass
class RunResult:
    action: str  # launched | already_running | updated_launched | update_failed_launched | self_replace_handoff | pending_applied_relaunched | pending_missing_launched | apply_failed_launched | apply_deferred_parent_alive | error
    launched: bool = False
    updated_from: str = ""
    updated_to: str = ""
    error: str = ""
    messages: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# 버전·설정
# ---------------------------------------------------------------------------


def parse_version(raw: str) -> tuple[int, ...]:
    nums: list[int] = []
    cleaned = str(raw or "0").strip().lstrip("vV")
    for part in cleaned.split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        nums.append(int(digits) if digits else 0)
    return tuple(nums) or (0,)


def is_newer_version(current: str, latest: str) -> bool:
    cur = list(parse_version(current))
    lat = list(parse_version(latest))
    length = max(len(cur), len(lat))
    cur.extend([0] * (length - len(cur)))
    lat.extend([0] * (length - len(lat)))
    return tuple(lat) > tuple(cur)


def read_local_version(app_dir: str | Path) -> str:
    """설치 폴더의 `aki_agent/__init__.py`(__version__)를 읽는다. 없으면 VERSION 파일을 본다."""
    root = Path(app_dir)
    for rel in ("aki_agent/__init__.py", "VERSION", "version.txt"):
        candidate = root / rel
        try:
            if not candidate.is_file():
                continue
            text = candidate.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if rel.endswith(".py"):
            m = _VERSION_IN_INIT_RE.search(text)
            if m:
                return m.group(1).strip().lstrip("vV")
        else:
            first = text.strip().splitlines()[0].strip() if text.strip() else ""
            if first:
                return first.lstrip("vV")
    return "0.0.0"


def load_updater_config(app_dir: str | Path) -> dict[str, Any]:
    """config/agent.example.json의 updater 기본값 위에 config/agent.json의 updater를 덮어쓴다."""
    root = Path(app_dir)
    updater: dict[str, Any] = {
        "enabled": True,
        "manifest_url": DEFAULT_MANIFEST_URL,
        "timeout_sec": 10,
        "download_timeout_sec": 180,
    }
    for rel in ("config/agent.example.json", "config/agent.json"):
        path = root / rel
        try:
            if not path.is_file():
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(data, dict) and isinstance(data.get("updater"), dict):
            updater.update(data["updater"])
    return updater


def resolve_app_dir(launcher_exe: str | Path) -> Path:
    """런처 위치에서 앱 루트를 계산한다(dist/AkiAgentLauncher.exe → dist의 부모)."""
    exe_dir = Path(launcher_exe).resolve().parent
    if exe_dir.name.lower() == "dist" and ((exe_dir.parent / "aki_agent").exists() or (exe_dir.parent / "config").exists()):
        return exe_dir.parent
    return exe_dir


def resolve_app_exe(app_dir: str | Path) -> Path | None:
    root = Path(app_dir)
    for rel in (APP_EXE_REL, (APP_EXE_NAME,)):
        cand = root.joinpath(*rel)
        if cand.is_file():
            return cand
    return None


def resolve_launcher_target_exe(app_dir: str | Path) -> Path:
    """업데이트 시 교체해야 할 런처 실행 파일 경로."""
    root = Path(app_dir)
    cand = root.joinpath(*LAUNCHER_EXE_REL)
    return cand


# ---------------------------------------------------------------------------
# 로그
# ---------------------------------------------------------------------------


def write_log(app_dir: str | Path, message: str) -> None:
    """outputs/logs/launcher.log에 한 줄 남긴다(실패해도 조용히 무시)."""
    try:
        root = Path(app_dir)
        log_path = root.joinpath(*LOG_REL)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if log_path.exists() and log_path.stat().st_size > LOG_MAX_BYTES:
                old = log_path.with_suffix(".log.1")
                if old.exists():
                    old.unlink()
                log_path.rename(old)
        except OSError:
            pass
        stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
        with log_path.open("a", encoding="utf-8", errors="replace") as f:
            f.write(f"[{stamp}] {message}\n")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# GitHub 릴리즈 확인 · 다운로드
# ---------------------------------------------------------------------------


def _extract_digest(raw_digest: Any) -> str:
    digest = str(raw_digest or "").strip().lower()
    if digest.startswith("sha256:"):
        cand = digest.split("sha256:", 1)[1].strip()
        if _SHA256_HEX_RE.match(cand):
            return cand
    elif _SHA256_HEX_RE.match(digest):
        return digest
    return ""


def parse_release_payload(data: dict[str, Any], current_version: str) -> UpdatePlan:
    """GitHub Releases API(`releases/latest`) 응답을 파싱한다(updater.py와 같은 규칙)."""
    if not isinstance(data, dict) or "tag_name" not in data:
        raise LauncherError("알 수 없는 업데이트 응답 형식입니다.")
    latest = str(data.get("tag_name", "")).strip()
    body = str(data.get("body", "") or "")
    assets = [a for a in (data.get("assets") or []) if isinstance(a, dict)]
    zip_assets = [a for a in assets if str(a.get("name", "")).lower().endswith(".zip")]
    chosen = next(
        (a for a in zip_assets if str(a.get("name", "")).lower().startswith("aki-agent")),
        zip_assets[0] if zip_assets else None,
    )
    download_url = str(chosen.get("browser_download_url", "")).strip() if chosen else ""
    sha = _extract_digest(chosen.get("digest", "")) if chosen else ""
    if not sha:
        m = _SHA256_IN_TEXT_RE.search(body)
        if m:
            sha = m.group(1).lower()
    if not sha:
        # 자산 옆에 올라온 .sha256 사이드카 파일에서 해시를 찾아 볼 수도 있지만, 본문/다이제스트 우선.
        sidecar = next((a for a in assets if str(a.get("name", "")).lower().endswith(".zip.sha256")), None)
        if sidecar is not None:
            download_url = download_url  # 사이드카는 참고용(네트워크 호출 최소화)
    return UpdatePlan(
        current_version=str(current_version or "0.0.0"),
        latest_version=latest,
        download_url=download_url,
        sha256=sha,
        has_update=bool(latest) and is_newer_version(current_version, latest),
        notes=body,
    )


def fetch_json(url: str, timeout: float = 10.0, opener: Callable[..., Any] | None = None) -> dict[str, Any]:
    req = urlrequest.Request(url, headers=dict(GITHUB_API_HEADERS))
    open_fn = opener or urlrequest.urlopen
    with open_fn(req, timeout=timeout) as resp:
        status = int(getattr(resp, "status", 200) or 200)
        raw = resp.read()
    if status >= 400:
        raise LauncherError(f"업데이트 서버 HTTP 오류({status})")
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise LauncherError(f"업데이트 응답 JSON 파싱 실패: {exc}") from exc
    if not isinstance(data, dict):
        raise LauncherError("업데이트 응답이 JSON 객체가 아닙니다.")
    return data


def check_for_update(
    app_dir: str | Path,
    current_version: str,
    timeout: float = 10.0,
    fetch_fn: Callable[[str, float], dict[str, Any]] | None = None,
) -> UpdatePlan | None:
    cfg = load_updater_config(app_dir)
    if not bool(cfg.get("enabled", False)):
        return None
    manifest_url = str(cfg.get("manifest_url", "") or "").strip()
    if not manifest_url:
        return None
    data = fetch_fn(manifest_url, timeout) if fetch_fn is not None else fetch_json(manifest_url, timeout)
    plan = parse_release_payload(data, current_version)
    if not plan.has_update:
        return plan
    if not plan.download_url:
        raise LauncherError("새 버전은 있지만 내려받을 zip 자산이 릴리즈에 없습니다.")
    if not plan.sha256:
        raise LauncherError("업데이트 보안 검증 실패: SHA-256 해시를 찾지 못했습니다.")
    return plan


def compute_sha256(path: str | Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        while chunk := f.read(chunk_size):
            h.update(chunk)
    return h.hexdigest().lower()


def download_and_verify(
    url: str,
    dest_path: str | Path,
    expected_sha256: str,
    timeout: float = 180.0,
    opener: Callable[..., Any] | None = None,
    progress_cb: Callable[[int, int], None] | None = None,
) -> Path:
    """zip을 스트리밍 저장하고 SHA-256을 검증한다. 실패 시 파일을 삭제한다.

    v0.8.0: progress_cb(받은_바이트, 전체_바이트)로 실제 다운로드 진행률을 알린다(Content-Length 없으면 total=0).
    """
    expected = str(expected_sha256 or "").strip().lower()
    if not expected:
        raise LauncherError("업데이트 보안 검증 실패: SHA-256 해시가 없습니다.")
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    req = urlrequest.Request(url, headers={"User-Agent": USER_AGENT})
    open_fn = opener or urlrequest.urlopen

    def _report(done: int, total: int) -> None:
        if progress_cb is None:
            return
        try:
            progress_cb(int(done), int(total))
        except Exception:
            pass

    try:
        h = hashlib.sha256()
        written = 0
        with open_fn(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            if status >= 400:
                raise LauncherError(f"업데이트 다운로드 HTTP 오류({status})")
            total = 0
            headers = getattr(resp, "headers", None)
            if headers is not None:
                try:
                    total = int(headers.get("Content-Length", 0) or 0)
                except (TypeError, ValueError):
                    total = 0
            _report(0, total)
            with part.open("wb") as out:
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    h.update(chunk)
                    written += len(chunk)
                    _report(written, total)
        if written == 0:
            raise LauncherError("다운로드된 업데이트 파일이 비어 있습니다.")
        actual = h.hexdigest().lower()
        if actual != expected:
            raise LauncherError(f"업데이트 파일 SHA-256 불일치(기대 {expected[:12]}…, 실제 {actual[:12]}…)")
        part.replace(dest)
        return dest
    except Exception:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# 안전 추출 · 파일 교체
# ---------------------------------------------------------------------------


def _is_preserved(rel_path: str, preserve_paths: tuple[str, ...] = PRESERVE_PATHS) -> bool:
    norm = rel_path.replace("\\", "/").lstrip("./")
    for p in preserve_paths:
        pn = p.replace("\\", "/").strip("/")
        if norm == pn or norm.startswith(pn + "/"):
            return True
    return False


def _strip_prefix(members: list[zipfile.ZipInfo]) -> str | None:
    top = {Path(m.filename).parts[0] for m in members if m.filename and not m.is_dir() and len(Path(m.filename).parts) > 1}
    return next(iter(top)) if len(top) == 1 else None


def extract_zip_safe(
    zip_path: str | Path,
    staging_dir: str | Path,
    preserve_paths: tuple[str, ...] = PRESERVE_PATHS,
) -> Path:
    """검증된 zip을 스테이징 폴더로 안전하게 푼다. 경로 탈출(..) 항목은 차단한다."""
    staging = Path(staging_dir).resolve()
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        bad = zf.testzip()
        if bad is not None:
            raise LauncherError(f"손상된 업데이트 압축 파일 항목: {bad}")
        members = zf.infolist()
        prefix = _strip_prefix(members)
        for info in members:
            if info.is_dir():
                continue
            parts = list(Path(info.filename).parts)
            if prefix and parts and parts[0] == prefix:
                parts = parts[1:]
            if not parts:
                continue
            if ".." in parts or Path(info.filename).is_absolute() or ":" in parts[0]:
                raise LauncherError(f"위험한 압축 경로 감지(차단): {info.filename}")
            rel = "/".join(parts)
            if _is_preserved(rel, preserve_paths):
                continue
            dest = (staging / rel).resolve()
            try:
                dest.relative_to(staging)
            except ValueError:
                raise LauncherError(f"스테이징 폴더 탈출 경로 감지(차단): {info.filename}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, dest.open("wb") as out:
                shutil.copyfileobj(src, out)
    return staging


def apply_staging(
    app_dir: str | Path,
    staging_dir: str | Path,
    *,
    running_exe: str | Path | None = None,
    backup_dir_name: str = BACKUP_DIR,
    copy_fn: Callable[[Path, Path], Any] = shutil.copy2,
    skip_rel_paths: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """스테이징 파일을 앱 폴더에 적용한다. 기존 파일은 `.backup_prev`에 백업하고 실패 시 원상 복구한다.

    - 현재 실행 중인 런처 파일(running_exe)과 같은 경로는 덮어쓸 수 없으므로 옆에 `.new`로 둔다.
    - v0.8.0 `skip_rel_paths`: 자동 핸드오버(임시 업데이터 사본)에서 영구 런처처럼 그대로 둘 파일을 건너뛴다.
    - 반환: {"applied": [...], "created": [...], "launcher_new": path|None, "skipped": [...]}
    """
    root = Path(app_dir).resolve()
    staging = Path(staging_dir).resolve()
    if not staging.is_dir():
        raise LauncherError(f"스테이징 폴더가 없습니다: {staging}")
    backup_root = root / (backup_dir_name or BACKUP_DIR)
    running = None
    if running_exe:
        try:
            running = Path(running_exe).resolve()
        except OSError:
            running = None
    skip_set = {str(p).replace("\\", "/").lstrip("./").lower() for p in (skip_rel_paths or ())}

    applied: list[str] = []
    skipped: list[str] = []
    backed_up: list[tuple[Path, Path]] = []
    created: list[Path] = []
    launcher_new: Path | None = None

    try:
        for src in sorted(staging.rglob("*")):
            if not src.is_file():
                continue
            rel = src.relative_to(staging).as_posix()
            if rel.lower() in skip_set:
                # 영구 런처 등 보존 대상: 삭제·이동·복사 없이 그대로 둔다.
                skipped.append(rel)
                continue
            dest = (root / rel).resolve()
            try:
                dest.relative_to(root)
            except ValueError:
                raise LauncherError(f"대상 폴더 탈출 경로 감지(차단): {rel}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            if running is not None and dest == running:
                # 실행 중인 런처 자신은 교체 불가 → 내용이 다를 때만 .new로 두고 self-replace 자식이 교체한다.
                same = False
                try:
                    same = dest.is_file() and compute_sha256(dest) == compute_sha256(src)
                except OSError:
                    same = False
                if same:
                    continue
                new_path = dest.with_name(dest.name + LAUNCHER_NEW_SUFFIX)
                shutil.copy2(src, new_path)
                launcher_new = new_path
                applied.append(rel)
                continue
            if dest.exists():
                bkp = backup_root / rel
                bkp.parent.mkdir(parents=True, exist_ok=True)
                copy_fn(dest, bkp)
                backed_up.append((dest, bkp))
            else:
                created.append(dest)
            copy_fn(src, dest)
            applied.append(rel)
    except Exception:
        # 롤백: 새로 만든 파일 삭제, 백업해 둔 파일 복원
        for p in created:
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        for dest, bkp in reversed(backed_up):
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(bkp, dest)
            except OSError:
                pass
        if launcher_new is not None:
            try:
                launcher_new.unlink(missing_ok=True)
            except OSError:
                pass
        raise

    return {
        "applied": applied,
        "created": [str(p) for p in created],
        "launcher_new": str(launcher_new) if launcher_new else "",
        "skipped": skipped,
    }


def cleanup_staging(app_dir: str | Path, staging_name: str = STAGING_DIR) -> None:
    staging = Path(app_dir) / staging_name
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)


# ---------------------------------------------------------------------------
# pending(앱 내 예약 업데이트)
# ---------------------------------------------------------------------------


def read_pending(app_dir: str | Path) -> dict[str, Any] | None:
    path = Path(app_dir) / PENDING_FILE
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def clear_pending(app_dir: str | Path) -> None:
    try:
        (Path(app_dir) / PENDING_FILE).unlink(missing_ok=True)
    except OSError:
        pass


def apply_pending_if_any(
    app_dir: str | Path,
    running_exe: str | Path | None = None,
    *,
    skip_rel_paths: tuple[str, ...] | None = None,
) -> dict[str, Any] | None:
    """앱이 남긴 `.update_pending.json` + `.update_staging`이 유효하면 네트워크 없이 적용한다."""
    pending = read_pending(app_dir)
    if not pending:
        return None
    staging_name = str(pending.get("staging_dir") or STAGING_DIR)
    staging = Path(app_dir) / staging_name
    if not staging.is_dir():
        clear_pending(app_dir)
        return None
    result = apply_staging(app_dir, staging, running_exe=running_exe, skip_rel_paths=skip_rel_paths)
    clear_pending(app_dir)
    cleanup_staging(app_dir, staging_name)
    return {"version": str(pending.get("version", "")), **result}


def write_last_error(app_dir: str | Path, message: str) -> None:
    """자동 업데이트 핸드오버 실패를 다음 앱 실행 때 알 수 있도록 남긴다(토큰·비밀값 없음)."""
    try:
        payload = {
            "time": datetime.now().astimezone().isoformat(timespec="seconds"),
            "message": str(message or "")[:800],
        }
        (Path(app_dir) / LAST_ERROR_FILE).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def read_last_error(app_dir: str | Path) -> dict[str, Any] | None:
    path = Path(app_dir) / LAST_ERROR_FILE
    try:
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def clear_last_error(app_dir: str | Path) -> None:
    try:
        (Path(app_dir) / LAST_ERROR_FILE).unlink(missing_ok=True)
    except OSError:
        pass


def run_apply_pending_and_relaunch(
    app_dir: str | Path,
    wait_pid: int | None = None,
    *,
    pid_alive_fn: Callable[[int], bool] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    wait_timeout_sec: float = 30.0,
    popen_fn: Callable[..., Any] | None = None,
    preserve_launcher: bool = True,
    max_apply_attempts: int = 8,
    apply_retry_delay_sec: float = 0.5,
) -> RunResult:
    """`--apply-pending-and-relaunch` 자식 모드 (v0.8.0 자동 업데이트 핸드오버).

    임시 폴더(%TEMP%\\aki_updater_*)로 복사되어 도는 업데이터 사본이 실행한다.
    1) 본 앱 PID가 끝나기를 기다린다(최대 wait_timeout_sec, 기본 30초).
       - 시간 초과 때까지 살아 있으면 덮어쓰지 않고 미루고(action=apply_deferred_parent_alive) 종료한다.
         예약본은 그대로 남아 다음 실행 때 적용된다.
    2) `.update_pending.json` + `.update_staging`을 설치 폴더에 적용한다(파일 잠김 시 몇 번 재시도).
       - 영구 런처(`dist/AkiAgentLauncher.exe`)는 이 자동 흐름에서 삭제·이동·교체하지 않는다.
       - 실패 시 롤백(apply_staging 내부) + `.update_last_error.json` 기록 → 원래 앱 다시 실행.
    3) 임시 업데이터 자신은 스스로 종료한다(호출자가 반환값으로 처리).

    반환 action: pending_applied_relaunched | pending_missing_launched | apply_failed_launched
    """
    root = Path(app_dir).resolve()
    result = RunResult(action="pending_missing_launched")
    write_log(root, f"apply-pending-and-relaunch start (pid={os.getpid()}, wait_pid={wait_pid})")

    injected_sleep = sleep_fn is not None
    sleep = sleep_fn or time.sleep
    alive = pid_alive_fn or default_is_pid_alive
    if wait_pid is not None:
        max_iters = max(1, int(max(0.1, float(wait_timeout_sec)) / 0.25))
        deadline = time.monotonic() + max(0.0, float(wait_timeout_sec))
        iters = 0
        while True:
            try:
                still_alive = bool(alive(int(wait_pid)))
            except Exception:
                still_alive = False
            if not still_alive:
                break
            if injected_sleep:
                if iters >= max_iters:
                    break
            elif time.monotonic() >= deadline:
                break
            sleep(0.25)
            iters += 1
        if still_alive:
            # 30초를 넘겨도 이전 앱이 살아 있으면(종료 지연·잠금) 무리하게 덮어쓰지 않고 다음 실행으로 미룬다.
            msg = (
                f"이전 앱(PID {wait_pid})이 {wait_timeout_sec:g}초 안에 종료되지 않아 "
                "업데이트 적용을 미뤘습니다. 예약본은 그대로 두었으니 다음 실행 때 적용됩니다."
            )
            write_log(root, msg)
            write_last_error(root, msg)
            result.action = "apply_deferred_parent_alive"
            result.error = msg
            result.messages.append(msg)
            return result

    pending = read_pending(root)
    staging_name = str((pending or {}).get("staging_dir") or STAGING_DIR)
    if not pending or not (root / staging_name).is_dir():
        write_log(root, "예약된 업데이트가 없어 원래 앱을 다시 실행합니다.")
        clear_pending(root)
        cleanup_staging(root, staging_name)
        app_exe = resolve_app_exe(root)
        result.launched = bool(app_exe is not None and launch_app(app_exe, root, popen_fn=popen_fn))
        result.action = "pending_missing_launched"
        return result

    before_version = read_local_version(root)
    skip = HANDOVER_PRESERVE_LAUNCHER_REL if preserve_launcher else None
    applied: dict[str, Any] | None = None
    last_exc: Exception | None = None
    for attempt in range(max(1, int(max_apply_attempts))):
        try:
            applied = apply_pending_if_any(root, running_exe=None, skip_rel_paths=skip)
            last_exc = None
            break
        except Exception as exc:
            last_exc = exc
            write_log(root, f"업데이트 적용 시도 {attempt + 1}/{max_apply_attempts} 실패: {exc}")
            if attempt < max(1, int(max_apply_attempts)) - 1:
                sleep(max(0.0, float(apply_retry_delay_sec)))

    if applied is None:
        msg = f"업데이트 적용 실패(원래 버전 {before_version} 유지): {last_exc}"
        write_log(root, msg)
        write_last_error(root, msg)
        # 손상된 예약본을 남기면 다음 실행마다 같은 실패가 반복되므로 정리한다(사용자는 다시 업데이트 확인).
        clear_pending(root)
        cleanup_staging(root, staging_name)
        result.error = msg
        result.action = "apply_failed_launched"
        result.messages.append(msg)
    else:
        result.updated_from = before_version
        result.updated_to = str(applied.get("version") or "")
        result.action = "pending_applied_relaunched"
        if applied.get("skipped"):
            write_log(root, f"영구 런처는 자동 핸드오버에서 그대로 유지: {', '.join(applied['skipped'])}")
        write_log(
            root,
            f"예약 업데이트 자동 적용 완료: {before_version} → {result.updated_to or 'new'} "
            f"(파일 {len(applied.get('applied', []))}개)",
        )
        clear_last_error(root)

    app_exe = resolve_app_exe(root)
    launched = bool(app_exe is not None and launch_app(app_exe, root, popen_fn=popen_fn))
    result.launched = launched
    if not launched:
        msg = "업데이트 후 AkiAgent.exe를 다시 실행하지 못했습니다."
        result.error = result.error or msg
        result.messages.append(msg)
        write_log(root, msg)
        write_last_error(root, msg)
    else:
        write_log(root, f"새 버전 앱 시작 (버전 {read_local_version(root)})")
    return result


# ---------------------------------------------------------------------------
# 프로세스 확인(Windows ctypes / 테스트 주입 가능)
# ---------------------------------------------------------------------------


def is_app_running_windows(image_name: str = APP_EXE_NAME) -> bool:  # pragma: no cover - Windows 전용
    try:
        import ctypes
        from ctypes import wintypes

        TH32CS_SNAPPROCESS = 0x00000002
        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        kernel32 = ctypes.windll.kernel32
        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap == INVALID_HANDLE_VALUE or not snap:
            return False
        target = str(image_name).lower()
        my_pid = os.getpid()
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            if not kernel32.Process32FirstW(snap, ctypes.byref(entry)):
                return False
            while True:
                if entry.th32ProcessID != my_pid and str(entry.szExeFile).lower() == target:
                    return True
                if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                    break
        finally:
            kernel32.CloseHandle(snap)
        return False
    except Exception:
        return False


def is_pid_alive_windows(pid: int) -> bool:  # pragma: no cover - Windows 전용
    try:
        import ctypes

        SYNCHRONIZE = 0x00100000
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        WAIT_TIMEOUT = 0x102
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(handle, 0) == WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False


def default_is_app_running() -> bool:
    if os.name == "nt":
        return is_app_running_windows(APP_EXE_NAME)
    return False


def default_is_pid_alive(pid: int) -> bool:
    if os.name == "nt":
        return is_pid_alive_windows(pid)
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# 런처 자기 교체 · 앱 실행
# ---------------------------------------------------------------------------


def spawn_self_replace(
    launcher_new: Path,
    launcher_target: Path,
    old_pid: int,
    app_exe: Path,
    app_dir: Path,
    *,
    popen_fn: Callable[..., Any] | None = None,
    copy_fn: Callable[[Path, Path], Any] = shutil.copy2,
) -> bool:
    """새 런처를 임시 폴더로 복사해 `--self-replace` 자식으로 띄운다(기존 런처는 곧 종료)."""
    try:
        tmp_dir = Path(tempfile.gettempdir())
        tmp_exe = tmp_dir / f"aki_launcher_replace_{old_pid}_{int(time.time())}.exe"
        copy_fn(launcher_new, tmp_exe)
        args = [
            str(tmp_exe),
            SELF_REPLACE_FLAG,
            str(launcher_target),
            str(old_pid),
            str(app_exe),
            str(app_dir),
        ]
        kwargs: dict[str, Any] = {"cwd": str(app_dir), "stdin": subprocess.DEVNULL}
        if os.name == "nt":
            kwargs["creationflags"] = CREATE_NO_WINDOW
        popen = popen_fn or subprocess.Popen
        popen(args, **kwargs)
        return True
    except Exception:
        return False


def run_self_replace(
    target_exe: str | Path,
    old_pid: int,
    app_exe: str | Path,
    app_dir: str | Path,
    *,
    pid_alive_fn: Callable[[int], bool] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    timeout_sec: float = 15.0,
    popen_fn: Callable[..., Any] | None = None,
) -> RunResult:
    """`--self-replace` 자식 모드: 기존 런처가 끝나기를 기다렸다가 자신을 target_exe로 바꾸고 앱을 띄운다."""
    alive_fn = pid_alive_fn or default_is_pid_alive
    sleep = sleep_fn or time.sleep
    my_exe = Path(sys.executable).resolve() if getattr(sys, "frozen", False) else None
    result = RunResult(action="self_replace_handoff")
    if not pid_alive_fn:
        # 실제 환경: 기본 함수가 mock이 아니면 timeout 적용
        deadline = time.monotonic() + max(1.0, timeout_sec)
        while alive_fn(int(old_pid)) and time.monotonic() < deadline:
            sleep(0.2)
    else:
        waited = 0
        while alive_fn(int(old_pid)) and waited < int(max(1, timeout_sec) * 5):
            sleep(0.2)
            waited += 1
    target = Path(target_exe)
    replaced = False
    try:
        src_exe = Path(my_exe) if my_exe is not None else target
        if my_exe is not None and my_exe == target.resolve():
            replaced = True  # 이미 새 런처 위치에서 실행 중
        else:
            for _ in range(25):
                try:
                    # v0.8.0: 원본을 바로 옮기면 도중에 target이 사라질 수 있어, 사본을 만들어 교체한다.
                    swap = target.with_name(target.name + ".swap")
                    shutil.copy2(src_exe, swap)
                    os.replace(str(swap), str(target))
                    replaced = True
                    break
                except Exception:
                    sleep(0.2)
        if replaced and target.is_file():
            write_log(app_dir, f"런처 자기 교체 완료({target.name} 유지)")
    except Exception as exc:
        result.messages.append(f"런처 교체 실패: {exc}")
        write_log(app_dir, f"런처 자기 교체 실패: {exc}")
    # 남은 스테이징 정리
    try:
        cleanup_staging(app_dir)
    except Exception:
        pass
    # 새 런처가 pending이 있으면 이어서 적용할 수도 있지만, 여기서는 앱 실행만 이어 받는다.
    result.launched = launch_app(app_exe, app_dir, popen_fn=popen_fn)
    result.action = "self_replace_handoff" if replaced else "self_replace_failed_launched"
    return result


def launch_app(app_exe: Path, app_dir: Path, popen_fn: Callable[..., Any] | None = None) -> bool:
    try:
        env = dict(os.environ)
        env[LAUNCHER_ENV] = "1"
        kwargs: dict[str, Any] = {"cwd": str(app_dir), "env": env, "stdin": subprocess.DEVNULL}
        if os.name == "nt":
            kwargs["creationflags"] = CREATE_NO_WINDOW
        popen = popen_fn or subprocess.Popen
        popen([str(app_exe), LAUNCH_APP_FLAG], **kwargs)
        return True
    except Exception:
        return False


def cleanup_stale_mei_dirs(temp_dir: str | Path | None = None, min_age_hours: float = 24.0) -> int:
    """이전에 비정상 종료된 PyInstaller onefile 해제 폴더(%TEMP%\\_MEI*)를 정리한다.

    - AkiAgent.exe가 떠 있지 않을 때만 호출한다.
    - 폴더 이름이 `_MEI`로 시작하고, 수정 시각이 `min_age_hours`보다 오래됐으며 삭제 가능한 것만 지운다.
    - 실패 항목은 그대로 둔다. 반환값: 지운 폴더 수.
    """
    root = Path(temp_dir) if temp_dir else Path(tempfile.gettempdir())
    removed = 0
    cutoff = time.time() - max(0.0, float(min_age_hours)) * 3600.0
    try:
        entries = list(root.iterdir())
    except OSError:
        return 0
    for entry in entries:
        try:
            if not entry.is_dir() or not entry.name.startswith("_MEI"):
                continue
            if entry.stat().st_mtime > cutoff:
                continue
            shutil.rmtree(entry)
            removed += 1
        except Exception:
            continue
    return removed


def show_error_dialog(title: str, message: str) -> None:  # pragma: no cover - Windows 전용
    try:
        if os.name == "nt":
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, str(message), str(title), 0x10)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 메인 진입점
# ---------------------------------------------------------------------------


def run_launcher(
    app_dir: str | Path,
    *,
    launcher_exe: str | Path | None = None,
    old_pid: int | None = None,
    argv: list[str] | None = None,
    is_app_running_fn: Callable[[], bool] | None = None,
    check_fn: Callable[[str | Path, str, float], UpdatePlan | None] | None = None,
    download_fn: Callable[[str, Path, str, float], Path] | None = None,
    popen_fn: Callable[..., Any] | None = None,
    error_dialog_fn: Callable[[str, str], None] | None = None,
    meipass_temp_dir: str | Path | None = None,
    do_cleanup_mei: bool = True,
) -> RunResult:
    """런처 본체: 중복 확인 → (예약 업데이트 or GitHub 확인) → 안전 교체 → 앱 실행.

    각 단계의 실패는 앱 실행을 막지 않는다. 이미 AkiAgent.exe가 떠 있으면 조용히 종료한다.
    """
    root = Path(app_dir).resolve()
    launcher = Path(launcher_exe).resolve() if launcher_exe is not None else (Path(sys.executable).resolve() if getattr(sys, "frozen", False) else None)
    me = old_pid if old_pid is not None else os.getpid()
    is_running = is_app_running_fn or default_is_app_running
    fetch = check_fn or (lambda d, v, t: check_for_update(d, v, t))
    downloader = download_fn or (lambda url, dest, sha, t: download_and_verify(url, dest, sha, t))
    show_error = error_dialog_fn or show_error_dialog
    result = RunResult(action="launched")

    write_log(root, f"launcher start (pid={me}, launcher={launcher}, local_version={read_local_version(root)})")

    # 1) 이미 앱이 떠 있으면 중복 실행으로 보고 아무것도 하지 않는다.
    try:
        if is_running():
            write_log(root, "AkiAgent.exe가 이미 실행 중 — 중복 실행으로 종료합니다.")
            result.action = "already_running"
            result.messages.append("AkiAgent.exe가 이미 실행 중입니다.")
            return result
    except Exception:
        pass

    app_exe = resolve_app_exe(root)
    if app_exe is None:
        msg = f"AkiAgent.exe를 찾을 수 없습니다: {root.joinpath(*APP_EXE_REL)}"
        write_log(root, msg)
        show_error("aki-agent 실행 오류", msg)
        result.action = "error"
        result.error = msg
        return result

    launcher_target = resolve_launcher_target_exe(root)
    # 2) 이전 실행에서 남은 새 런처(.new)가 있으면 자기 교체부터 처리한다.
    new_pending = launcher_target.with_name(launcher_target.name + LAUNCHER_NEW_SUFFIX)
    if new_pending.is_file() and launcher is not None and launcher_target.exists():
        if spawn_self_replace(new_pending, launcher_target, me, app_exe, root, popen_fn=popen_fn):
            write_log(root, "새 런처(.new) 발견 — self-replace 자식으로 교체·앱 실행을 넘깁니다.")
            result.action = "self_replace_handoff"
            result.launched = True
            return result

    current_version = read_local_version(root)
    updated_from = ""
    updated_to = ""
    update_error = ""

    # 3) 앱 내 '업데이트 확인'이 예약해 둔 준비본이 있으면 먼저 적용한다.
    try:
        applied_pending = apply_pending_if_any(root, running_exe=launcher)
        if applied_pending is not None:
            updated_from = current_version
            updated_to = str(applied_pending.get("version") or "new")
            current_version = read_local_version(root) or updated_to.lstrip("v")
            write_log(root, f"예약된 업데이트 적용 완료: {updated_from} → {updated_to} (파일 {len(applied_pending.get('applied', []))}개)")
            if applied_pending.get("launcher_new"):
                new_pending = Path(str(applied_pending["launcher_new"]))
    except Exception as exc:
        update_error = f"예약 업데이트 적용 실패: {exc}"
        write_log(root, update_error)
        clear_pending(root)
        cleanup_staging(root)

    # 4) 예약본을 적용하지 못했거나 없으면 GitHub 최신 릴리즈를 확인한다.
    if not updated_to:
        try:
            plan = fetch(root, current_version, float(load_updater_config(root).get("timeout_sec", 10) or 10))
            if plan is not None and plan.has_update:
                with tempfile.TemporaryDirectory(prefix="aki_launcher_") as td:
                    zip_path = downloader(
                        plan.download_url,
                        Path(td) / "update.zip",
                        plan.sha256,
                        float(load_updater_config(root).get("download_timeout_sec", 180) or 180),
                    )
                    staging = root / STAGING_DIR
                    extract_zip_safe(zip_path, staging)
                apply_res = apply_staging(root, staging, running_exe=launcher)
                cleanup_staging(root)
                clear_pending(root)
                updated_from = current_version
                updated_to = plan.latest_version
                write_log(
                    root,
                    f"업데이트 적용 완료: {updated_from} → {updated_to} (파일 {len(apply_res.get('applied', []))}개)",
                )
                if apply_res.get("launcher_new"):
                    new_pending = Path(str(apply_res["launcher_new"]))
            else:
                write_log(root, f"최신 버전입니다(현재 {current_version}).")
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            # 오프라인·네트워크 실패는 조용히 넘어가고 그냥 앱을 실행한다.
            write_log(root, f"업데이트 확인/다운로드 건너뜀(네트워크): {exc}")
        except Exception as exc:
            update_error = str(exc)
            write_log(root, f"업데이트 실패(원래 버전 유지): {exc}")
            # 해시 불일치·손상 등은 안내한다(원래 버전은 그대로).
            try:
                show_error("aki-agent 업데이트", f"업데이트를 적용하지 못해 원래 버전으로 실행합니다.\n{exc}")
            except Exception:
                pass

    # 5) 앱 실행 전 이전 crash 잔여 _MEI* 정리(있으면 조용히, 실패 무시)
    if do_cleanup_mei:
        try:
            removed = cleanup_stale_mei_dirs(meipass_temp_dir)
            if removed:
                write_log(root, f"오래된 PyInstaller 임시 폴더 {removed}개 정리")
        except Exception:
            pass

    # 6) 새 런처가 있으면 self-replace 자식에게 교체+앱 실행을 넘기고 종료
    if new_pending.is_file() and launcher is not None and launcher_target.exists():
        if spawn_self_replace(new_pending, launcher_target, me, app_exe, root, popen_fn=popen_fn):
            write_log(root, "런처 교체(.new) → self-replace 자식이 새 앱을 실행합니다.")
            result.action = "self_replace_handoff"
            result.updated_from = updated_from
            result.updated_to = updated_to
            result.launched = True
            return result

    # 7) 앱 실행
    launched = launch_app(app_exe, root, popen_fn=popen_fn)
    result.launched = launched
    result.updated_from = updated_from
    result.updated_to = updated_to
    result.error = update_error
    if launched:
        result.action = "updated_launched" if updated_to else "launched"
        write_log(root, f"AkiAgent.exe 시작 (버전 {read_local_version(root)})")
    else:
        result.action = "error"
        result.error = result.error or "AkiAgent.exe 실행 실패"
        write_log(root, f"AkiAgent.exe 실행 실패: {root}")
        show_error("aki-agent 실행 오류", f"AkiAgent.exe를 실행하지 못했습니다.\n{app_exe}")
    return result


def main(argv: list[str] | None = None) -> int:
    """run_launcher.py / AkiAgentLauncher.exe 진입점."""
    args = list(sys.argv[1:] if argv is None else argv)
    frozen = bool(getattr(sys, "frozen", False))
    my_exe = Path(sys.executable).resolve() if frozen else Path(__file__).resolve().parent / "run_launcher.py"
    # --apply-pending-and-relaunch <app_dir> [--wait-pid <pid>] (v0.8.0 임시 업데이터 사본 모드)
    if APPLY_RELAUNCH_FLAG in args:
        idx = args.index(APPLY_RELAUNCH_FLAG)
        try:
            app_dir_s = args[idx + 1]
        except IndexError:
            return 1
        wait_pid: int | None = None
        if WAIT_PID_FLAG in args:
            j = args.index(WAIT_PID_FLAG)
            try:
                wait_pid = int(args[j + 1])
            except (IndexError, ValueError):
                wait_pid = None
        try:
            res = run_apply_pending_and_relaunch(app_dir_s, wait_pid)
            return 0 if res.launched else 1
        except Exception as exc:  # pragma: no cover - 최상위 안전망
            write_log(app_dir_s, f"apply-pending-and-relaunch 예외: {exc}")
            write_last_error(app_dir_s, f"업데이트 적용 중 예외: {exc}")
            return 1
    # --self-replace <target> <old_pid> <app_exe> <app_dir>
    if SELF_REPLACE_FLAG in args:
        idx = args.index(SELF_REPLACE_FLAG)
        try:
            target, old_pid_s, app_exe_s, app_dir_s = args[idx + 1 : idx + 5]
            res = run_self_replace(target, int(old_pid_s), app_exe_s, app_dir_s)
            return 0 if res.launched else 1
        except Exception:
            return 1
    app_dir = resolve_app_dir(my_exe)
    res = run_launcher(app_dir, launcher_exe=my_exe if frozen else None, old_pid=os.getpid(), argv=args)
    return 0 if res.launched or res.action == "already_running" or res.action == "self_replace_handoff" else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
