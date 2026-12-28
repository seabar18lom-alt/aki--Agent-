"""aki-agent v0.5.0 실행 시 자동 업데이트 end-to-end 모듈.

필수 안전장치:
- `updater.enabled: false`이거나 `manifest_url`이 비어 있으면 안전하게 건너뜀.
- `download_update_zip()`는 스트리밍 저장 + SHA-256 검증을 수행하며, 실패 시 임시 파일을 삭제한다.
- `perform_update()`는 이미 최신 버전이면 다운로드를 건너뛰고, 일반 Python 실행 시 `apply_zip_update()`로 인플레이스 적용,
  Windows `.exe`(`getattr(sys, "frozen", False)`) 실행 시 스테이징 후 `updater.bat` 실행 및 종료 신호를 반환한다.
- 기존 사용자 데이터(`config/agent.json`, `memory/`, `outputs/`, `workspace/`, `client_secrets.json`, `token.json`)는 절대 덮어쓰지 않는다.
- 적용 전 기존 코드 파일을 `.backup_prev`로 백업하고, 실패 시 자동 롤백한다.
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
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import requests

UPDATE_PENDING_FILE = ".update_pending.json"
UPDATE_STAGING_DIR = ".update_staging"
UPDATE_SKIP_FLAG = "--skip-update-check"
LAUNCHER_ENV = "AKI_LAUNCHED_BY_LAUNCHER"
# v0.8.0 자동 업데이트 핸드오버: 임시 사본 업데이터가 이 플래그로 실행된다(aki_bootstrap.py).
APPLY_RELAUNCH_FLAG = "--apply-pending-and-relaunch"
WAIT_PID_FLAG = "--wait-pid"
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
LAUNCHER_EXE_REL = ("dist", "AkiAgentLauncher.exe")

DEFAULT_PRESERVE_PATHS = (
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

CREATE_NO_WINDOW = 0x08000000

# GitHub API는 User-Agent 헤더를 요구한다. (테스트에서 주입하는 http_get은 시그니처 호환을 위해 헤더 없이 호출)
UPDATER_USER_AGENT = "aki-agent-updater"
GITHUB_API_HEADERS = {
    "User-Agent": UPDATER_USER_AGENT,
    "Accept": "application/vnd.github+json",
}
_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_SHA256_IN_TEXT_RE = re.compile(r"sha-?256\s*[:=]\s*`?([0-9a-fA-F]{64})`?", re.IGNORECASE)


class UpdateError(RuntimeError):
    """업데이트 확인·다운로드·검증·적용 실패 예외."""


@dataclass(slots=True)
class UpdateInfo:
    current_version: str
    latest_version: str
    download_url: str
    sha256: str
    release_notes: str = ""
    has_update: bool = False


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


def compute_file_sha256(file_path: Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with Path(file_path).open("rb") as f:
        while chunk := f.read(chunk_size):
            h.update(chunk)
    return h.hexdigest().lower()


def verify_sha256(file_path: Path, expected_sha256: str) -> bool:
    expected = str(expected_sha256 or "").strip().lower()
    if not expected:
        raise UpdateError("업데이트 보안 검증 실패: manifest에 SHA-256 해시가 없습니다.")
    actual = compute_file_sha256(file_path)
    if actual != expected:
        raise UpdateError(f"업데이트 파일 SHA-256 불일치! (기대: {expected[:12]}..., 실제: {actual[:12]}...)")
    return True


def _is_preserved(rel_path: str, preserve_paths: tuple[str, ...]) -> bool:
    norm = rel_path.replace("\\", "/").lstrip("./")
    for p in preserve_paths:
        pn = p.replace("\\", "/").strip("/")
        if norm == pn or norm.startswith(pn + "/"):
            return True
    return False


def _format_http_error_ko(exc: Exception, stage: str) -> UpdateError:
    if isinstance(exc, UpdateError):
        return exc
    if isinstance(exc, (requests.exceptions.Timeout, TimeoutError)):
        return UpdateError(f"업데이트 {stage} 시간 초과: 네트워크 상태를 확인한 뒤 다시 시도해 주세요.")
    if isinstance(exc, (requests.exceptions.ConnectionError, ConnectionError)):
        return UpdateError(f"업데이트 서버에 연결할 수 없습니다({stage}): 인터넷 연결 또는 방화벽을 확인해 주세요.")
    if isinstance(exc, requests.exceptions.HTTPError):
        resp = getattr(exc, "response", None)
        code = getattr(resp, "status_code", None)
        if code == 403:
            return UpdateError(f"업데이트 서버 접근이 제한되었습니다(HTTP 403, GitHub API 호출 한도 초과 가능). 잠시 후 다시 시도해 주세요.")
        if code == 404:
            return UpdateError(f"업데이트 릴리즈를 찾을 수 없습니다(HTTP 404). 설정의 업데이트 URL을 확인해 주세요.")
        return UpdateError(f"업데이트 서버 HTTP 오류({code or 'unknown'}, {stage}): {exc}")
    if isinstance(exc, requests.exceptions.RequestException):
        return UpdateError(f"업데이트 네트워크 오류({stage}): {exc}")
    return UpdateError(f"업데이트 {stage} 실패: {exc}")


def _extract_valid_digest_sha(raw_digest: Any) -> str:
    digest = str(raw_digest or "").strip().lower()
    if digest.startswith("sha256:"):
        cand = digest.split("sha256:", 1)[1].strip()
        if _SHA256_HEX_RE.match(cand):
            return cand
    elif _SHA256_HEX_RE.match(digest):
        return digest
    return ""


def _parse_manifest(data: dict[str, Any], current_version: str) -> UpdateInfo:
    if "version" in data and "download_url" in data:
        latest = str(data.get("version", "")).strip()
        url = str(data.get("download_url", "")).strip()
        sha = str(data.get("sha256", "")).strip().lower()
        notes = str(data.get("notes", "") or data.get("release_notes", ""))
        return UpdateInfo(
            current_version=current_version,
            latest_version=latest,
            download_url=url,
            sha256=sha,
            release_notes=notes,
            has_update=is_newer_version(current_version, latest) if latest else False,
        )
    if "tag_name" in data:
        latest = str(data.get("tag_name", "")).strip()
        url = ""
        sha = _extract_valid_digest_sha(data.get("sha256", ""))
        body = str(data.get("body", "") or "")
        zip_assets = [
            asset
            for asset in (data.get("assets") or [])
            if isinstance(asset, dict) and str(asset.get("name", "")).lower().endswith(".zip")
        ]
        # aki-agent*.zip 자산을 우선 선택하고, 없으면 첫 번째 .zip 자산을 사용한다.
        chosen_asset = next(
            (a for a in zip_assets if str(a.get("name", "")).lower().startswith("aki-agent")),
            zip_assets[0] if zip_assets else None,
        )
        if chosen_asset is not None:
            url = str(chosen_asset.get("browser_download_url", "")).strip()
            digest_sha = _extract_valid_digest_sha(chosen_asset.get("digest", ""))
            if digest_sha:
                sha = digest_sha
        if not sha:
            # GitHub Releases API가 자산 digest를 생략하거나 비어 있는 경우 릴리즈 본문의 `sha256: <HEX>` 표기를 사용한다.
            # 해시를 찾지 못하면 빈 값으로 남고, 다운로드 단계의 verify_sha256이 업데이트를 차단한다.
            m = _SHA256_IN_TEXT_RE.search(body)
            if m:
                sha = m.group(1).lower()
        return UpdateInfo(
            current_version=current_version,
            latest_version=latest,
            download_url=url,
            sha256=sha,
            release_notes=body,
            has_update=is_newer_version(current_version, latest) if latest else False,
        )
    raise UpdateError("알 수 없는 업데이트 manifest 형식입니다.")


def check_for_update(
    updater_cfg: dict[str, Any] | None,
    current_version: str,
    http_get: Callable[..., Any] | None = None,
) -> UpdateInfo | None:
    """업데이트가 켜져 있고 manifest_url이 설정되어 있을 때만 원격 버전을 확인한다."""
    cfg = dict(updater_cfg or {})
    if not bool(cfg.get("enabled", False)):
        return None
    manifest_url = str(cfg.get("manifest_url", "") or "").strip()
    if not manifest_url:
        return None
    timeout = float(cfg.get("timeout_sec", 10.0))
    try:
        if http_get is None:
            resp = requests.get(manifest_url, timeout=timeout, headers=dict(GITHUB_API_HEADERS))
        else:
            resp = http_get(manifest_url, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
    except UpdateError:
        raise
    except ValueError as exc:
        raise UpdateError(f"업데이트 응답 JSON 파싱 실패: {exc}") from exc
    except Exception as exc:
        raise _format_http_error_ko(exc, "확인") from exc
    if not isinstance(data, dict):
        raise UpdateError("업데이트 응답이 JSON 객체가 아닙니다.")
    return _parse_manifest(data, current_version)


def download_update_zip(
    url: str,
    dest_dir: Path,
    expected_sha256: str,
    timeout_sec: float = 60.0,
    http_get: Callable[..., Any] | None = None,
    progress_cb: Callable[[int, int], None] | None = None,
) -> Path:
    """스트리밍으로 zip을 내려받아 SHA-256을 검증한다. 실패 시 임시 파일을 삭제한다.

    v0.8.0: progress_cb(받은_바이트, 전체_바이트)로 실제 다운로드 진행률을 알린다.
    전체 크기는 HTTP Content-Length 헤더에서만 읽는다(없으면 0 → 퍼센트를 지어내지 않는다).
    """
    clean_url = str(url or "").strip()
    if not clean_url:
        raise UpdateError("업데이트 다운로드 URL이 비어 있습니다.")
    if not str(expected_sha256 or "").strip():
        raise UpdateError("업데이트 보안 검증 실패: manifest에 SHA-256 해시가 없습니다.")
    dest_dir = Path(dest_dir).resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_dir / "update_download.zip.part"
    final_path = dest_dir / "update_download.zip"

    def _report(done: int, total: int) -> None:
        if progress_cb is None:
            return
        try:
            progress_cb(int(done), int(total))
        except Exception:
            pass

    try:
        if http_get is None:
            resp = requests.get(
                clean_url,
                stream=True,
                timeout=timeout_sec,
                headers={"User-Agent": UPDATER_USER_AGENT},
            )
        else:
            resp = http_get(clean_url, stream=True, timeout=timeout_sec)
        resp.raise_for_status()
        total_bytes = 0
        try:
            headers = getattr(resp, "headers", None) or {}
            total_bytes = int(headers.get("Content-Length", 0) or 0)
        except (TypeError, ValueError):
            total_bytes = 0
        _report(0, total_bytes)
        written_bytes = 0
        with tmp_path.open("wb") as out:
            iter_fn = getattr(resp, "iter_content", None)
            if callable(iter_fn):
                for chunk in iter_fn(chunk_size=1024 * 256):
                    if chunk:
                        out.write(chunk)
                        written_bytes += len(chunk)
                        _report(written_bytes, total_bytes)
            else:
                content = getattr(resp, "content", b"")
                if not content:
                    raise UpdateError("다운로드된 업데이트 파일이 비어 있습니다.")
                out.write(content)
                written_bytes = len(content)
                _report(written_bytes, total_bytes)
        if written_bytes == 0:
            raise UpdateError("다운로드된 업데이트 파일이 비어 있습니다.")
        verify_sha256(tmp_path, expected_sha256)
        tmp_path.replace(final_path)
        return final_path
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        final_path.unlink(missing_ok=True)
        if isinstance(exc, UpdateError):
            raise
        raise _format_http_error_ko(exc, "다운로드") from exc


def _strip_prefix_for_members(members: list[zipfile.ZipInfo]) -> str | None:
    top_prefixes = {
        Path(m.filename).parts[0]
        for m in members
        if m.filename and not m.is_dir() and len(Path(m.filename).parts) > 1
    }
    return next(iter(top_prefixes)) if len(top_prefixes) == 1 else None


def extract_zip_to_staging(
    zip_path: Path,
    staging_dir: Path,
    expected_sha256: str,
    preserve_paths: tuple[str, ...] = DEFAULT_PRESERVE_PATHS,
) -> Path:
    """검증된 zip을 임시 스테이징 폴더로 안전하게 풀어 놓는다(exe 교체용)."""
    verify_sha256(zip_path, expected_sha256)
    staging_dir = Path(staging_dir).resolve()
    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(zip_path, "r") as zf:
        bad = zf.testzip()
        if bad is not None:
            raise UpdateError(f"손상된 업데이트 압축 파일 항목: {bad}")
        members = zf.infolist()
        strip_prefix = _strip_prefix_for_members(members)
        for info in members:
            if info.is_dir():
                continue
            parts = list(Path(info.filename).parts)
            if strip_prefix and parts and parts[0] == strip_prefix:
                parts = parts[1:]
            if not parts:
                continue
            rel_str = "/".join(parts)
            if ".." in parts or Path(rel_str).is_absolute():
                raise UpdateError(f"위험한 압축 경로 감지(차단): {info.filename}")
            if _is_preserved(rel_str, preserve_paths):
                continue
            dest = (staging_dir / rel_str).resolve()
            if not str(dest).startswith(str(staging_dir)):
                raise UpdateError(f"스테이징 폴더 탈출 경로 감지(차단): {info.filename}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, dest.open("wb") as out:
                shutil.copyfileobj(src, out)
    return staging_dir


def apply_zip_update(
    zip_path: Path,
    target_dir: Path,
    expected_sha256: str,
    preserve_paths: tuple[str, ...] = DEFAULT_PRESERVE_PATHS,
    backup_dir_name: str = ".backup_prev",
) -> list[str]:
    """SHA-256 검증 -> .backup_prev 백업 -> 사용자 데이터 보존 추출 -> 실패 시 롤백."""
    target_dir = Path(target_dir).resolve()
    zip_path = Path(zip_path).resolve()
    verify_sha256(zip_path, expected_sha256)

    backup_dir = target_dir / backup_dir_name
    if backup_dir.exists():
        shutil.rmtree(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)

    applied: list[str] = []
    created_new: list[Path] = []
    backed_up: list[tuple[Path, Path]] = []

    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                raise UpdateError(f"손상된 업데이트 압축 파일 항목: {bad}")
            members = zf.infolist()
            strip_prefix = _strip_prefix_for_members(members)

            for info in members:
                if info.is_dir():
                    continue
                parts = list(Path(info.filename).parts)
                if strip_prefix and parts and parts[0] == strip_prefix:
                    parts = parts[1:]
                if not parts:
                    continue
                rel_str = "/".join(parts)
                if ".." in parts or Path(rel_str).is_absolute():
                    raise UpdateError(f"위험한 압축 경로 감지(차단): {info.filename}")
                if _is_preserved(rel_str, preserve_paths):
                    continue

                dest = (target_dir / rel_str).resolve()
                if not str(dest).startswith(str(target_dir)):
                    raise UpdateError(f"대상 폴더 탈출 경로 감지(차단): {info.filename}")

                if dest.exists():
                    bkp = backup_dir / rel_str
                    bkp.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(dest, bkp)
                    backed_up.append((dest, bkp))
                else:
                    created_new.append(dest)

                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, dest.open("wb") as out:
                    shutil.copyfileobj(src, out)
                applied.append(rel_str)
    except Exception:
        for new_file in created_new:
            try:
                new_file.unlink(missing_ok=True)
            except Exception:
                pass
        for dest, bkp in backed_up:
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(bkp, dest)
            except Exception:
                pass
        raise

    return applied


def write_updater_bat(
    base_dir: Path,
    staging_dir: Path,
    exe_name: str = "AkiAgent.exe",
    backup_dir_name: str = ".backup_prev",
) -> Path:
    """잠긴 Windows .exe 교체를 위한 순수 ASCII + CRLF updater.bat을 생성한다.

    한글 경로에서도 순수 ASCII를 유지하기 위해 `%~dp0` 기반 상대 경로를 우선 사용한다.
    """
    dst_path = Path(base_dir).resolve()
    src_path = Path(staging_dir).resolve()
    bat_path = dst_path / "updater.bat"
    backup_name = str(backup_dir_name or ".backup_prev").strip() or ".backup_prev"

    try:
        rel_src = src_path.relative_to(dst_path)
        src_expr = str(rel_src).replace("/", "\\")
        staging_inside = True
    except ValueError:
        src_expr = str(src_path)
        staging_inside = False

    lines = [
        "@echo off",
        "setlocal EnableExtensions",
        'set "APP_DIR=%~dp0"',
        'if "%APP_DIR:~-1%"=="\\" set "APP_DIR=%APP_DIR:~0,-1%"',
        'cd /d "%APP_DIR%"',
        "echo [aki-agent updater] Waiting for app to exit...",
        "set /a TRIES=0",
        ":wait_loop",
        f'tasklist /FI "IMAGENAME eq {exe_name}" 2>nul | find /I "{exe_name}" >nul',
        "if errorlevel 1 goto do_copy",
        "set /a TRIES+=1",
        "if %TRIES% GEQ 12 goto do_copy",
        "timeout /t 1 /nobreak >nul",
        "goto wait_loop",
        ":do_copy",
        "timeout /t 1 /nobreak >nul",
        f'if not exist "{backup_name}" mkdir "{backup_name}"',
        f'if exist "dist\\{exe_name}" copy /y "dist\\{exe_name}" "{backup_name}\\{exe_name}" >nul',
        (
            f'robocopy "{src_expr}" "." /E /R:5 /W:2 '
            "/XF agent.json persona.aki.json client_secrets.json token.json "
            "pending_actions.json upload_ledger.json api_usage.json updater.bat "
            f'/XD memory outputs workspace inputs .venv "{backup_name}" .update_staging >nul'
        ),
        "if errorlevel 8 (",
        f"    echo [ERROR] Update copy failed. Check {backup_name}.",
        f'    if exist "{backup_name}\\{exe_name}" copy /y "{backup_name}\\{exe_name}" "dist\\{exe_name}" >nul',
        "    pause",
        "    exit /b 1",
        ")",
    ]
    if staging_inside:
        lines.append(f'if exist "{src_expr}" rmdir /s /q "{src_expr}" >nul 2>&1')
    lines.extend(
        [
            f'if exist "dist\\{exe_name}" start "" "%APP_DIR%\\dist\\{exe_name}"',
            "echo [OK] Update completed.",
            "exit /b 0",
        ]
    )
    payload = "\r\n".join(lines) + "\r\n"
    try:
        encoded = payload.encode("ascii")
    except UnicodeEncodeError:
        encoded = ("@echo off\r\nchcp 65001 >nul\r\n" + "\r\n".join(lines[1:]) + "\r\n").encode("utf-8")
    bat_path.write_bytes(encoded)
    return bat_path


def launched_by_launcher(argv: list[str] | None = None, env: dict[str, str] | None = None) -> bool:
    """v0.7.2: 부트스트랩 런처가 띄운 실행인지 판별한다(런처가 이미 업데이트를 처리했으므로 앱 시작 시 재확인을 건너뛴다)."""
    args = list(sys.argv if argv is None else argv)
    environ = dict(os.environ if env is None else env)
    if UPDATE_SKIP_FLAG in args:
        return True
    return str(environ.get(LAUNCHER_ENV, "")).strip() in ("1", "true", "True")


def write_update_pending(
    target_dir: Path,
    version: str,
    sha256: str,
    *,
    source: str = "in_app",
    staging_dir: str = UPDATE_STAGING_DIR,
) -> Path:
    """v0.7.2: 앱이 준비만 해 둔 업데이트를 다음 런처 실행 때 적용하도록 예약 파일을 쿤다."""
    target = Path(target_dir).resolve()
    pending_path = target / UPDATE_PENDING_FILE
    payload = {
        "version": str(version or "").strip(),
        "sha256": str(sha256 or "").strip().lower(),
        "staging_dir": str(staging_dir or UPDATE_STAGING_DIR),
        "source": str(source or "in_app"),
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    pending_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return pending_path


def read_update_pending(target_dir: Path) -> dict[str, Any] | None:
    path = Path(target_dir).resolve() / UPDATE_PENDING_FILE
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def clear_update_pending(target_dir: Path) -> None:
    path = Path(target_dir).resolve() / UPDATE_PENDING_FILE
    try:
        path.unlink(missing_ok=True)
    except Exception:
        pass


def resolve_launcher_for_handover(target_dir: Path) -> Path | None:
    """자동 업데이트 핸드오버에 복사해 쓸 새 런처를 찾는다(삭제·이동하지 않음).

    v0.8.0: **스테이징된 새 버전의 `dist/AkiAgentLauncher.exe`를 우선** 쓰는다.
    (기존 설치 폴더의 런처가 v0.7.3처럼 `--apply-pending-and-relaunch` 플래그를 모르거나
     파일이 사라졌어도 자동 핸드오버가 동작하게 하기 위함)
    """
    root = Path(target_dir).resolve()
    candidates = (
        root / UPDATE_STAGING_DIR / "dist" / "AkiAgentLauncher.exe",
        root.joinpath(*LAUNCHER_EXE_REL),
        root / "AkiAgentLauncher.exe",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def spawn_update_handover(
    target_dir: Path,
    parent_pid: int,
    *,
    launcher_path: str | Path | None = None,
    temp_dir: str | Path | None = None,
    popen_fn: Callable[..., Any] | None = None,
    copy_fn: Callable[[Path, Path], Any] = shutil.copy2,
) -> dict[str, Any]:
    """v0.8.0: 임시 폴더로 업데이터(런처) 사본을 복사해 detached로 띄운다.

    - 사본: `%TEMP%\\aki_updater_<pid>_<ts>\\AkiAgentUpdater.exe` (소스: 스테이징된 새 런처 우선 → 설치 폴더 런처)
    - 인자: `--apply-pending-and-relaunch <app_dir> --wait-pid <pid>`
    - 부모 앱은 곧 종료되고, 사본이 PID 종료 대기 → 스테이징 적용 → `dist\\AkiAgent.exe` 재실행을 한다.
    - 영구 `dist\\AkiAgentLauncher.exe`는 복사 원본으로만 읽고 삭제·이동·교체하지 않는다.
    - 반환: {"spawned": bool, "temp_exe": str, "error": str}
    """
    root = Path(target_dir).resolve()
    src = Path(launcher_path) if launcher_path else resolve_launcher_for_handover(root)
    if src is None or not src.is_file():
        return {"spawned": False, "temp_exe": "", "error": "설치 폴더에 AkiAgentLauncher.exe가 없어요"}
    try:
        tmp_root = Path(temp_dir) if temp_dir else Path(tempfile.gettempdir())
        work = tmp_root / f"aki_updater_{int(parent_pid)}_{int(time.time())}"
        work.mkdir(parents=True, exist_ok=True)
        temp_exe = work / "AkiAgentUpdater.exe"
        copy_fn(src, temp_exe)
        if not temp_exe.is_file() or temp_exe.stat().st_size <= 0:
            return {"spawned": False, "temp_exe": str(temp_exe), "error": "임시 업데이터 사본을 만들지 못했어요"}
        args = [
            str(temp_exe),
            APPLY_RELAUNCH_FLAG,
            str(root),
            WAIT_PID_FLAG,
            str(int(parent_pid)),
        ]
        kwargs: dict[str, Any] = {
            "cwd": str(root),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "close_fds": True,
        }
        if os.name == "nt":
            # 부모(앱)가 종료해도 살아 있도록 콘솔·그룹에서 분리한다.
            kwargs["creationflags"] = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        popen = popen_fn or subprocess.Popen
        popen(args, **kwargs)
        return {"spawned": True, "temp_exe": str(temp_exe), "error": ""}
    except Exception as exc:
        return {"spawned": False, "temp_exe": "", "error": f"임시 업데이터 실행 실패: {exc}"}


def _resolve_progress(progress: Any = None) -> Any:
    if progress is not None:
        return progress
    try:
        from aki_agent.progress import get_progress_tracker

        return get_progress_tracker()
    except Exception:
        return None


def stage_update_for_launcher(
    upd: UpdateInfo,
    target_dir: Path,
    timeout_sec: float = 60.0,
    http_get: Callable[..., Any] | None = None,
    preserve_paths: tuple[str, ...] = DEFAULT_PRESERVE_PATHS,
    staging_dir_name: str = UPDATE_STAGING_DIR,
    progress: Any = None,
) -> dict[str, Any]:
    """v0.8.0: 실행 중인 .exe를 건드리지 않고 새 버전을 .update_staging에 준비만 해 둔다.

    실제 파일 교체는 앱이 종료된 뒤 자동 핸드오버(임시 업데이터 사본) 또는 수동 실행한
    AkiAgentLauncher.exe가 한다. 진행률은 실제 단계 수 + 실제 다운로드 바이트로만 보고한다.
    """
    target_dir = Path(target_dir).resolve()
    if not upd.has_update or not is_newer_version(upd.current_version, upd.latest_version):
        return {
            "mode": "up_to_date",
            "version": upd.current_version,
            "latest_version": upd.latest_version,
            "applied_count": 0,
            "requires_exit": False,
            "message": f"이미 최신 버전(v{upd.current_version})입니다.",
        }
    if not str(upd.sha256 or "").strip():
        raise UpdateError("업데이트 보안 검증 실패: manifest에 SHA-256 해시가 없습니다.")

    tracker = _resolve_progress(progress)
    if tracker is not None:
        tracker.start(f"업데이트 v{upd.latest_version} 준비", ["다운로드", "압축 검증·해제", "업데이트 예약"])
    try:
        staging = target_dir / str(staging_dir_name or UPDATE_STAGING_DIR)
        with tempfile.TemporaryDirectory(prefix="aki_upd_") as tmp_dir_str:
            tmp_dir = Path(tmp_dir_str)
            if tracker is not None:
                tracker.set_stage(1, "다운로드")
            zip_path = download_update_zip(
                url=upd.download_url,
                dest_dir=tmp_dir,
                expected_sha256=upd.sha256,
                timeout_sec=timeout_sec,
                http_get=http_get,
                progress_cb=tracker.bytes_callback() if tracker is not None else None,
            )
            if tracker is not None:
                tracker.set_stage(2, "압축 검증·해제")
            extract_zip_to_staging(zip_path, staging, upd.sha256, preserve_paths=preserve_paths)
        if tracker is not None:
            tracker.set_stage(3, "업데이트 예약")
        pending_path = write_update_pending(
            target_dir,
            version=upd.latest_version,
            sha256=upd.sha256,
            source="in_app",
            staging_dir=str(staging_dir_name or UPDATE_STAGING_DIR),
        )
    except Exception as exc:
        if tracker is not None:
            tracker.finish(False, f"업데이트 준비 실패: {exc}")
        raise
    if tracker is not None:
        tracker.finish(True, f"v{upd.latest_version} 업데이트 준비 완료")
    return {
        "mode": "staged_for_launcher",
        "version": upd.latest_version,
        "staging_dir": str(staging),
        "pending_file": str(pending_path),
        "applied_count": 0,
        "requires_exit": True,
        "message": (
            f"v{upd.latest_version} 업데이트를 준비했어요. 앱을 종료하고 업데이트합니다. 자동으로 다시 켜집니다."
        ),
    }


def perform_update(
    upd: UpdateInfo,
    target_dir: Path,
    is_frozen_exe: bool | None = None,
    timeout_sec: float = 60.0,
    http_get: Callable[..., Any] | None = None,
    launcher: Callable[..., Any] | None = None,
    preserve_paths: tuple[str, ...] = DEFAULT_PRESERVE_PATHS,
    backup_dir_name: str = ".backup_prev",
    progress: Any = None,
    parent_pid: int | None = None,
    handover: bool = True,
    temp_dir: str | Path | None = None,
    launcher_path: str | Path | None = None,
) -> dict[str, Any]:
    """원클릭 업데이트 실행: 최신 여부 확인 → 다운로드 → SHA-256 검증 → 적용 또는 스테이징 + 자동 핸드오버.

    v0.8.0부터 Windows .exe(frozen) 실행 중에는 `.update_staging` 준비 후
    임시 폴더 사본 업데이터(`--apply-pending-and-relaunch`)를 detached로 먼저 띄우고,
    앱은 종료만 한다. 사본이 PID 종료 대기 → 스테이징 적용 → 새 `AkiAgent.exe` 재실행까지 한다.
    영구 `dist\\AkiAgentLauncher.exe`는 자동 흐름에서 건드리지 않는다.
    `handover=False` 또는 사본 생성·실행 실패 시에는 기존처럼 예약만 남기고(다음 수동 런처 실행 때 적용) 안내한다.
    """
    target_dir = Path(target_dir).resolve()
    if not upd.has_update or not is_newer_version(upd.current_version, upd.latest_version):
        return {
            "mode": "up_to_date",
            "version": upd.current_version,
            "latest_version": upd.latest_version,
            "applied_count": 0,
            "requires_exit": False,
            "message": f"이미 최신 버전(v{upd.current_version})입니다.",
        }
    if not str(upd.sha256 or "").strip():
        raise UpdateError("업데이트 보안 검증 실패: manifest에 SHA-256 해시가 없습니다.")

    frozen = bool(getattr(sys, "frozen", False)) if is_frozen_exe is None else bool(is_frozen_exe)
    if frozen:
        staged = stage_update_for_launcher(
            upd,
            target_dir,
            timeout_sec=timeout_sec,
            http_get=http_get,
            preserve_paths=preserve_paths,
            progress=progress,
        )
        if staged.get("mode") != "staged_for_launcher":
            return staged
        if not handover:
            return staged
        result = spawn_update_handover(
            target_dir,
            int(parent_pid if parent_pid is not None else os.getpid()),
            launcher_path=launcher_path,
            temp_dir=temp_dir,
            popen_fn=launcher,
        )
        staged["handover"] = result
        if result.get("spawned"):
            staged["requires_exit"] = True
            staged["message"] = (
                f"v{upd.latest_version} 업데이트를 준비했어요. 앱을 종료하고 업데이트합니다. 자동으로 다시 켜집니다."
            )
        else:
            # 임시 업데이터를 못 띄우면 앱은 계속 띄워 둔다(트레이가 handover.spawned=False를 보고 종료하지 않음).
            # 예약본(.update_pending.json + .update_staging)은 남아 있으므로 다음 런처 실행 때 적용된다.
            staged["requires_exit"] = True
            staged["message"] = (
                f"v{upd.latest_version} 업데이트를 준비했어요. 다만 자동 업데이터를 시작하지 못했어요"
                f"({result.get('error', '알 수 없는 이유')}). 앱을 다시 켜면 AkiAgentLauncher.exe가 교체합니다."
            )
        return staged

    tracker = _resolve_progress(progress)
    if tracker is not None:
        tracker.start(f"업데이트 v{upd.latest_version} 적용", ["다운로드", "압축 검증·적용"])
    try:
        with tempfile.TemporaryDirectory(prefix="aki_upd_") as tmp_dir_str:
            tmp_dir = Path(tmp_dir_str)
            if tracker is not None:
                tracker.set_stage(1, "다운로드")
            zip_path = download_update_zip(
                url=upd.download_url,
                dest_dir=tmp_dir,
                expected_sha256=upd.sha256,
                timeout_sec=timeout_sec,
                http_get=http_get,
                progress_cb=tracker.bytes_callback() if tracker is not None else None,
            )
            if tracker is not None:
                tracker.set_stage(2, "압축 검증·적용")
            applied = apply_zip_update(
                zip_path=zip_path,
                target_dir=target_dir,
                expected_sha256=upd.sha256,
                preserve_paths=preserve_paths,
                backup_dir_name=backup_dir_name,
            )
    except Exception as exc:
        if tracker is not None:
            tracker.finish(False, f"업데이트 적용 실패: {exc}")
        raise
    if tracker is not None:
        tracker.finish(True, f"v{upd.latest_version} 업데이트 적용 완료")
    return {
        "mode": "in_place",
        "version": upd.latest_version,
        "applied_count": len(applied),
        "applied_files": applied,
        "requires_exit": False,
    }
